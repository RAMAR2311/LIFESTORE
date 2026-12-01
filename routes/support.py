from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import login_required, current_user
from models import (
    db, Technician, TechnicalService, SupportServiceCatalog,
    Product, Warranty, Branch, AuditLog, BranchStock, StockAdjustment, Retoma, Sale
)
from services.stock_service import get_or_create_branch_stock, sync_global_product_stock
from datetime import datetime, date
from decimal import Decimal
import pytz
import os
import re

support_bp = Blueprint('support_bp', __name__)

TIPOS_ARREGLO = [
    'Cambio de Pantalla / Display',
    'Cambio de Batería',
    'Flex Batería',
    'Pin de Carga / Puerto USB',
    'Cámara Frontal / Trasera',
    'Micrófono / Altavoz / Auricular',
    'Tapa Trasera / Carcasa / Chasis',
    'Reparación de Placa / Corto / IC',
    'Falla de Señal / Antena / Baseband',
    'Software / Flasheo / Reinstalación',
    'Mantenimiento / Limpieza / Humedad',
    'Botones / Flex de Encendido o Volumen',
    'Diagnóstico General / Revisión'
]


def _limpiar_monto(raw_val, default=0.0):
    if raw_val is None:
        return float(default)
    s = str(raw_val).replace('$', '').strip()
    if not s:
        return float(default)
    if re.match(r'^\d+\.\d{1,2}$', s):
        try:
            return float(s)
        except ValueError:
            return float(default)
    s_clean = re.sub(r'[^\d]', '', s)
    try:
        return float(s_clean) if s_clean else float(default)
    except ValueError:
        return float(default)


def obtener_hora_bogota():
    tz = pytz.timezone('America/Bogota')
    return datetime.now(tz)


@support_bp.route('/')
@login_required
def index():
    """Tablero principal de Soporte Técnico."""
    if not current_user.tiene_permiso('soporte_tecnico'):
        flash('Tu perfil no tiene permiso habilitado para Soporte Técnico.', 'warning')
        return redirect(url_for('sales_bp.caja_visual'))

    filtro_origen = request.args.get('origen', '').strip() # 'INVENTARIO', 'GARANTIA', 'EXTERNO', 'RETOMA' o vacío
    filtro_tecnico = request.args.get('tecnico_id', type=int)
    filtro_tipo = request.args.get('tipo_arreglo', '').strip()
    filtro_estado = request.args.get('estado', '').strip() # 'EN_REVISION', 'EN_REPARACION', 'REPARADO', etc.
    q = request.args.get('q', '').strip()

    query = TechnicalService.query

    # Restricción por sucursal (para vendedores)
    if current_user.rol == 'vendedor':
        if current_user.branch_id:
            query = query.filter(TechnicalService.branch_id == current_user.branch_id)
    else:
        active_b_id = session.get('active_branch_id')
        if active_b_id:
            query = query.filter(TechnicalService.branch_id == int(active_b_id))

    # Filtros avanzados
    if filtro_origen:
        query = query.filter(TechnicalService.origen == filtro_origen)
    if filtro_tecnico:
        query = query.filter(TechnicalService.technician_id == filtro_tecnico)
    if filtro_tipo:
        query = query.filter(TechnicalService.tipo_arreglo == filtro_tipo)
    if filtro_estado:
        query = query.filter(TechnicalService.estado == filtro_estado)
    if q:
        query = query.filter(
            db.or_(
                TechnicalService.imei.ilike(f'%{q}%'),
                TechnicalService.modelo.ilike(f'%{q}%'),
                TechnicalService.marca.ilike(f'%{q}%'),
                TechnicalService.motivo_falla.ilike(f'%{q}%'),
                TechnicalService.cliente_nombre.ilike(f'%{q}%'),
                TechnicalService.cliente_documento.ilike(f'%{q}%'),
                TechnicalService.cliente_telefono.ilike(f'%{q}%')
            )
        )

    servicios = query.order_by(TechnicalService.fecha_ingreso.desc()).all()
    tecnicos = Technician.query.order_by(Technician.nombre.asc()).all()
    from models import Asesor
    asesores = Asesor.query.filter_by(activo=True).order_by(Asesor.nombre.asc()).all()
    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.id.asc()).all()
    catalogo_servicios = SupportServiceCatalog.query.order_by(
        SupportServiceCatalog.activo.desc(),
        SupportServiceCatalog.nombre.asc()
    ).all()
    catalogo_servicios_activos = [srv for srv in catalogo_servicios if srv.activo]

    # Conteos rápidos para badges de estados
    base_counts = TechnicalService.query
    if current_user.rol == 'vendedor' and current_user.branch_id:
        base_counts = base_counts.filter(TechnicalService.branch_id == current_user.branch_id)
    elif session.get('active_branch_id'):
        base_counts = base_counts.filter(TechnicalService.branch_id == int(session.get('active_branch_id')))

    en_taller_count = base_counts.filter(TechnicalService.estado.in_(['EN_REVISION', 'EN_REPARACION'])).count()
    reparados_count = base_counts.filter(TechnicalService.estado == 'REPARADO').count()
    inventario_count = base_counts.filter(TechnicalService.origen == 'INVENTARIO').count()
    garantia_count = base_counts.filter(TechnicalService.origen == 'GARANTIA').count()
    externo_count = base_counts.filter(TechnicalService.origen == 'EXTERNO').count()

    return render_template(
        'support/index.html',
        servicios=servicios,
        tecnicos=tecnicos,
        asesores=asesores,
        sucursales=sucursales,
        catalogo_servicios=catalogo_servicios,
        catalogo_servicios_activos=catalogo_servicios_activos,
        tipos_arreglo=TIPOS_ARREGLO,
        filtro_origen=filtro_origen,
        filtro_tecnico=filtro_tecnico,
        filtro_tipo=filtro_tipo,
        filtro_estado=filtro_estado,
        q=q,
        en_taller_count=en_taller_count,
        reparados_count=reparados_count,
        inventario_count=inventario_count,
        garantia_count=garantia_count,
        externo_count=externo_count
    )


@support_bp.route('/tecnicos', methods=['POST'])
@login_required
def crear_tecnico():
    """Crear o registrar un técnico / taller externo."""
    if current_user.rol not in ['admin', 'bodega', 'vendedor', 'vendedor_bodega', 'coordinador']:
        flash('No tienes permisos para crear técnicos.', 'danger')
        return redirect(url_for('support_bp.index'))

    nombre = request.form.get('nombre', '').strip()
    telefono = request.form.get('telefono', '').strip()
    especialidad = request.form.get('especialidad', '').strip()
    direccion_taller = request.form.get('direccion_taller', '').strip()

    if not nombre:
        flash('El nombre del técnico o taller es obligatorio.', 'warning')
        return redirect(url_for('support_bp.index'))

    nuevo_tecnico = Technician(
        nombre=nombre,
        telefono=telefono,
        especialidad=especialidad,
        direccion_taller=direccion_taller,
        activo=True
    )
    db.session.add(nuevo_tecnico)
    db.session.commit()

    AuditLog.registrar(
        action='CREAR_TECNICO',
        user_id=current_user.id,
        motivo=f'Registro de nuevo técnico {nombre}',
        target_id=nuevo_tecnico.id,
        target_type='TECHNICIAN'
    )
    db.session.commit()

    flash(f'Técnico "{nombre}" creado con éxito.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/registrar_externo', methods=['POST'])
@login_required
def registrar_externo():
    """Registra un equipo externo traído por un cliente (de otro local o ciudad) en Soporte Técnico."""
    if not current_user.tiene_permiso('soporte_tecnico'):
        flash('Tu perfil no tiene permiso habilitado para Soporte Técnico.', 'warning')
        return redirect(url_for('sales_bp.caja_visual'))

    cliente_nombre = request.form.get('cliente_nombre', '').strip()
    cliente_documento = request.form.get('cliente_documento', '').strip()
    cliente_telefono = request.form.get('cliente_telefono', '').strip()
    marca = request.form.get('marca', '').strip()
    modelo = request.form.get('modelo', '').strip()
    capacidad = request.form.get('capacidad', '').strip()
    color = request.form.get('color', '').strip()
    imei = request.form.get('imei', '').strip() or None
    motivo_falla = request.form.get('motivo_falla', '').strip()

    service_catalog_id = request.form.get('service_catalog_id', type=int)
    tipo_arreglo = request.form.get('tipo_arreglo', '').strip()
    technician_id = request.form.get('technician_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int)
    fecha_estimada_str = request.form.get('fecha_estimada', '').strip()
    accion_post = request.form.get('accion_post', 'lista').strip()

    if not cliente_nombre or not modelo or not motivo_falla:
        flash('El nombre del cliente, el modelo del equipo y la falla reportada son obligatorios.', 'warning')
        return redirect(url_for('support_bp.index'))

    cat_srv = SupportServiceCatalog.query.get(service_catalog_id) if service_catalog_id else None
    if cat_srv and not tipo_arreglo:
        tipo_arreglo = cat_srv.nombre
    if tipo_arreglo == 'Otro':
        otro_tipo = request.form.get('tipo_arreglo_otro', '').strip()
        tipo_arreglo = otro_tipo or 'Servicio Técnico General'
    if not tipo_arreglo:
        tipo_arreglo = cat_srv.nombre if cat_srv else 'Diagnóstico General / Revisión'

    costo_reparacion = _limpiar_monto(
        request.form.get('costo_reparacion'),
        float(cat_srv.costo_base) if cat_srv else 0.0
    )
    precio_cliente = _limpiar_monto(
        request.form.get('precio_cliente'),
        float(cat_srv.precio_sugerido) if cat_srv else 0.0
    )

    if current_user.rol == 'vendedor':
        branch_id = current_user.branch_id
    else:
        branch_id = request.form.get('branch_id', type=int) or session.get('active_branch_id')
    if not branch_id:
        default_b = Branch.query.filter_by(activa=True).order_by(Branch.id.asc()).first()
        branch_id = default_b.id if default_b else 1

    fecha_estimada = None
    if fecha_estimada_str:
        try:
            fecha_estimada = datetime.strptime(fecha_estimada_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    servicio = TechnicalService(
        origen='EXTERNO',
        branch_id=int(branch_id),
        technician_id=technician_id,
        asesor_id=asesor_id,
        service_catalog_id=cat_srv.id if cat_srv else None,
        created_by_id=current_user.id,
        cliente_nombre=cliente_nombre,
        cliente_documento=cliente_documento,
        cliente_telefono=cliente_telefono,
        marca=marca,
        modelo=modelo,
        capacidad=capacidad,
        color=color,
        imei=imei,
        motivo_falla=motivo_falla,
        tipo_arreglo=tipo_arreglo,
        estado='EN_REVISION',
        costo_reparacion=costo_reparacion,
        precio_cliente=precio_cliente,
        fecha_estimada=fecha_estimada
    )
    db.session.add(servicio)
    db.session.commit()

    AuditLog.registrar(
        action='INGRESO_SOPORTE_EXTERNO',
        user_id=current_user.id,
        motivo=f'Recepción equipo externo {marca} {modelo} de {cliente_nombre} | Servicio: {tipo_arreglo}',
        target_id=servicio.id,
        target_type='TECHNICAL_SERVICE'
    )
    db.session.commit()

    flash(f'Orden #{servicio.id} registrada para equipo externo "{marca} {modelo}" de {cliente_nombre}.', 'success')
    if accion_post == 'ticket':
        return redirect(url_for('support_bp.ticket_recepcion', id=servicio.id))
    return redirect(url_for('support_bp.index'))


@support_bp.route('/ticket-recepcion/<int:id>', methods=['GET'])
def ticket_recepcion(id):
    """Tirilla térmica 80mm de recepción de equipo en Soporte Técnico (accesible por enlace al cliente)."""
    from services.public_links import generar_token_documento

    servicio = TechnicalService.query.get_or_404(id)
    public_token = generar_token_documento('support', servicio.id)
    public_url = url_for('support_bp.ticket_recepcion', id=servicio.id, t=public_token, autoprint='0', _external=True)
    return render_template('support/ticket_recepcion.html', servicio=servicio, public_url=public_url)


@support_bp.route('/servicios/crear', methods=['POST'])
@login_required
def crear_servicio_catalogo():
    """Crea un nuevo servicio en el catálogo de Soporte Técnico."""
    if not current_user.tiene_permiso('soporte_tecnico'):
        flash('No tienes permiso para gestionar el catálogo de servicios.', 'danger')
        return redirect(url_for('support_bp.index'))

    nombre = request.form.get('nombre', '').strip()
    categoria = request.form.get('categoria', 'General').strip() or 'General'
    descripcion = request.form.get('descripcion', '').strip()
    costo_base = _limpiar_monto(request.form.get('costo_base'), 0.0)
    precio_sugerido = _limpiar_monto(request.form.get('precio_sugerido'), 0.0)
    precio_minimo = _limpiar_monto(request.form.get('precio_minimo'), precio_sugerido)

    if not nombre:
        flash('El nombre del servicio es obligatorio.', 'warning')
        return redirect(url_for('support_bp.index'))

    nuevo_srv = SupportServiceCatalog(
        nombre=nombre,
        categoria=categoria,
        descripcion=descripcion,
        costo_base=costo_base,
        precio_sugerido=precio_sugerido,
        precio_minimo=precio_minimo,
        activo=True
    )
    db.session.add(nuevo_srv)
    db.session.commit()

    AuditLog.registrar(
        action='CREAR_SERVICIO_SOPORTE',
        user_id=current_user.id,
        motivo=f'Creación servicio "{nombre}" (Costo: ${costo_base:,.0f} / Precio: ${precio_sugerido:,.0f})'.replace(',', '.'),
        target_id=nuevo_srv.id,
        target_type='SUPPORT_SERVICE_CATALOG'
    )
    db.session.commit()

    flash(f'Servicio "{nombre}" creado en el catálogo con éxito.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/servicios/<int:id>/editar', methods=['POST'])
@login_required
def editar_servicio_catalogo(id):
    """Actualiza un servicio del catálogo de Soporte Técnico."""
    if not current_user.tiene_permiso('soporte_tecnico'):
        flash('No tienes permiso para editar servicios.', 'danger')
        return redirect(url_for('support_bp.index'))

    srv = SupportServiceCatalog.query.get_or_404(id)
    nombre = request.form.get('nombre', '').strip()
    if nombre:
        srv.nombre = nombre
    categoria = request.form.get('categoria', '').strip()
    if categoria:
        srv.categoria = categoria
    srv.descripcion = request.form.get('descripcion', '').strip()
    srv.costo_base = _limpiar_monto(request.form.get('costo_base'), float(srv.costo_base or 0))
    srv.precio_sugerido = _limpiar_monto(request.form.get('precio_sugerido'), float(srv.precio_sugerido or 0))
    srv.precio_minimo = _limpiar_monto(request.form.get('precio_minimo'), float(srv.precio_minimo or srv.precio_sugerido or 0))
    db.session.commit()

    flash(f'Servicio "{srv.nombre}" actualizado correctamente.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/servicios/<int:id>/toggle', methods=['POST'])
@login_required
def toggle_servicio_catalogo(id):
    """Activa o desactiva un servicio del catálogo."""
    if not current_user.tiene_permiso('soporte_tecnico'):
        flash('No tienes permiso para modificar servicios.', 'danger')
        return redirect(url_for('support_bp.index'))

    srv = SupportServiceCatalog.query.get_or_404(id)
    srv.activo = not srv.activo
    db.session.commit()
    estado_txt = 'activado' if srv.activo else 'desactivado'
    flash(f'Servicio "{srv.nombre}" {estado_txt}.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/api/servicios', methods=['GET'])
@login_required
def api_listar_servicios():
    """Retorna el catálogo de servicios activos en JSON para Caja y Soporte."""
    servicios = SupportServiceCatalog.query.filter_by(activo=True).order_by(SupportServiceCatalog.nombre.asc()).all()
    return jsonify({
        'success': True,
        'servicios': [
            {
                'id': s.id,
                'nombre': s.nombre,
                'categoria': s.categoria,
                'descripcion': s.descripcion or '',
                'costo_base': float(s.costo_base or 0),
                'precio_sugerido': float(s.precio_sugerido or 0),
                'precio_minimo': float(s.precio_minimo or s.precio_sugerido or 0),
                'ganancia': s.ganancia_sugerida,
                'rentabilidad_pct': s.rentabilidad_pct
            }
            for s in servicios
        ]
    })


@support_bp.route('/enviar_desde_inventario/<int:product_id>', methods=['POST'])
@login_required
def enviar_desde_inventario(product_id):
    """Envía un celular del inventario directo a soporte técnico."""
    producto = Product.query.get_or_404(product_id)

    if producto.tipo_inventario != 'celulares':
        flash('Solo se pueden enviar celulares al soporte técnico.', 'danger')
        return redirect(url_for('celulares_bp.inventario'))

    technician_id = request.form.get('technician_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int)
    tipo_arreglo = request.form.get('tipo_arreglo', '').strip()
    if tipo_arreglo == 'Otro':
        otro_tipo = request.form.get('tipo_arreglo_otro', '').strip()
        if otro_tipo:
            tipo_arreglo = f"Otro: {otro_tipo}"
    if not tipo_arreglo:
        tipo_arreglo = 'Diagnóstico General / Revisión'
    motivo_falla = request.form.get('motivo_falla', '').strip()
    fecha_estimada_str = request.form.get('fecha_estimada', '').strip()

    if not motivo_falla:
        flash('Debe especificar el motivo o falla que presenta el equipo.', 'warning')
        return redirect(url_for('celulares_bp.inventario'))

    fecha_estimada = None
    if fecha_estimada_str:
        try:
            fecha_estimada = datetime.strptime(fecha_estimada_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    # Sucursal de origen del equipo (se toma la sede donde tiene stock activo o sucursal actual)
    branch_id = None
    for bs in producto.branch_stocks:
        if bs.cantidad > 0:
            branch_id = bs.branch_id
            break
    if not branch_id:
        branch_id = current_user.branch_id or (session.get('active_branch_id') or None)
    if not branch_id:
        default_b = Branch.query.filter_by(activa=True).first()
        branch_id = default_b.id if default_b else 1

    # Crear la orden de servicio técnico
    servicio = TechnicalService(
        origen='INVENTARIO',
        product_id=producto.id,
        branch_id=branch_id,
        technician_id=technician_id,
        asesor_id=asesor_id,
        created_by_id=current_user.id,
        marca=producto.marca,
        modelo=producto.modelo_celular or producto.nombre,
        imei=producto.imei,
        color=producto.color,
        motivo_falla=motivo_falla,
        tipo_arreglo=tipo_arreglo,
        estado='EN_REVISION',
        fecha_estimada=fecha_estimada
    )
    db.session.add(servicio)

    # Nota en observaciones del producto para alertar en inventario
    producto.observacion = f"[EN TALLER / SOPORTE TÉCNICO]: {motivo_falla} | Falla: {tipo_arreglo}"
    db.session.commit()

    AuditLog.registrar(
        action='ENVIO_SOPORTE_INVENTARIO',
        user_id=current_user.id,
        motivo=f'Envío de celular IMEI {producto.imei} a soporte técnico por {tipo_arreglo}',
        target_id=servicio.id,
        target_type='TECHNICAL_SERVICE'
    )
    db.session.commit()

    flash(f'Celular {producto.modelo_celular or producto.nombre} (IMEI: {producto.imei}) enviado exitosamente a Soporte Técnico.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/enviar_desde_garantia/<int:warranty_id>', methods=['POST'])
@login_required
def enviar_desde_garantia(warranty_id):
    """Envía un equipo con garantía radicada al taller de soporte técnico."""
    garantia = Warranty.query.get_or_404(warranty_id)

    technician_id = request.form.get('technician_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int)
    tipo_arreglo = request.form.get('tipo_arreglo', '').strip()
    if tipo_arreglo == 'Otro':
        otro_tipo = request.form.get('tipo_arreglo_otro', '').strip()
        if otro_tipo:
            tipo_arreglo = f"Otro: {otro_tipo}"
    if not tipo_arreglo:
        tipo_arreglo = 'Garantía / Reparación de Falla'
    motivo_falla = request.form.get('motivo_falla', '').strip() or (garantia.motivo_reportado or garantia.reason)
    fecha_estimada_str = request.form.get('fecha_estimada', '').strip()

    fecha_estimada = None
    if fecha_estimada_str:
        try:
            fecha_estimada = datetime.strptime(fecha_estimada_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    # Datos del equipo/artículo asociado a la garantía
    prod = garantia.product
    imei = (prod.imei if (prod and prod.imei) else None) or getattr(garantia, 'imei_manual', None)
    marca = (prod.marca if (prod and prod.marca) else ('Accesorio' if not garantia.es_celular else 'N/A'))
    modelo = (prod.modelo_celular or prod.nombre) if prod else (garantia.nombre_manual or 'Artículo Garantía')
    color = prod.color if prod else None

    servicio = TechnicalService(
        origen='GARANTIA',
        warranty_id=garantia.id,
        product_id=prod.id if prod else None,
        branch_id=garantia.branch_id,
        technician_id=technician_id,
        asesor_id=asesor_id or garantia.asesor_id,
        created_by_id=current_user.id,
        cliente_nombre=garantia.cliente_nombre_display,
        cliente_documento=garantia.cliente_documento_display,
        cliente_telefono=garantia.cliente_telefono_display,
        marca=marca,
        modelo=modelo,
        imei=imei,
        color=color,
        motivo_falla=motivo_falla,
        tipo_arreglo=tipo_arreglo,
        estado='EN_REVISION',
        fecha_estimada=fecha_estimada
    )
    db.session.add(servicio)

    garantia.estado_equipo_recibido = 'EN_TALLER'
    nota_taller = f"[EN TALLER TÉCNICO]: Asignado para reparación de {tipo_arreglo}."
    garantia.admin_notes = f"{garantia.admin_notes} | {nota_taller}".strip(' |') if garantia.admin_notes else nota_taller
    db.session.commit()

    AuditLog.registrar(
        action='ENVIO_SOPORTE_GARANTIA',
        user_id=current_user.id,
        motivo=f'Garantía #{garantia.id} enviada a soporte técnico por {tipo_arreglo}',
        target_id=servicio.id,
        target_type='TECHNICAL_SERVICE'
    )
    db.session.commit()

    flash(f'Garantía #{garantia.id} derivada exitosamente al módulo de Soporte Técnico.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/actualizar_estado/<int:id>', methods=['POST'])
@login_required
def actualizar_estado(id):
    """Actualiza estado, servicio, precio al cliente, diagnóstico, solución y costo de un servicio técnico."""
    servicio = TechnicalService.query.get_or_404(id)

    nuevo_estado = request.form.get('estado', '').strip()
    diagnostico = request.form.get('diagnostico_tecnico', '').strip()
    solucion = request.form.get('solucion_aplicada', '').strip()
    costo_str = request.form.get('costo_reparacion', '').strip()
    precio_str = request.form.get('precio_cliente', '').strip()
    service_catalog_id = request.form.get('service_catalog_id', type=int)
    tipo_arreglo_form = request.form.get('tipo_arreglo', '').strip()
    technician_id = request.form.get('technician_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int)

    if nuevo_estado:
        servicio.estado = nuevo_estado
    if diagnostico:
        servicio.diagnostico_tecnico = diagnostico
    if solucion:
        servicio.solucion_aplicada = solucion
    if technician_id:
        servicio.technician_id = technician_id
    if asesor_id:
        servicio.asesor_id = asesor_id
    if service_catalog_id:
        cat_srv = SupportServiceCatalog.query.get(service_catalog_id)
        if cat_srv:
            servicio.service_catalog_id = cat_srv.id
            if not tipo_arreglo_form:
                servicio.tipo_arreglo = cat_srv.nombre
    elif request.form.get('service_catalog_id') == '':
        servicio.service_catalog_id = None
    if tipo_arreglo_form:
        servicio.tipo_arreglo = tipo_arreglo_form
    if costo_str != '':
        servicio.costo_reparacion = _limpiar_monto(costo_str, servicio.costo_reparacion or 0.0)
    if precio_str != '':
        servicio.precio_cliente = _limpiar_monto(precio_str, servicio.precio_cliente or 0.0)

    if nuevo_estado in ['REPARADO', 'ENTREGADO', 'NO_REPARABLE']:
        servicio.fecha_salida = obtener_hora_bogota()
        servicio.resolved_by_id = current_user.id

        # Si viene de inventario, gestionar reintegración y sede
        if servicio.origen == 'INVENTARIO' and servicio.producto:
            target_branch = servicio.branch_id
            if not target_branch:
                target_branch = current_user.branch_id or (session.get('active_branch_id') or None)
                if not target_branch:
                    default_b = Branch.query.filter_by(activa=True).first()
                    target_branch = default_b.id if default_b else 1
                servicio.branch_id = target_branch

            branch_obj = Branch.query.get(target_branch)
            branch_nom = branch_obj.nombre if branch_obj else 'Sede de Origen'

            if nuevo_estado in ['REPARADO', 'ENTREGADO']:
                for bs in servicio.producto.branch_stocks:
                    if bs.branch_id != target_branch and bs.cantidad > 0:
                        bs.cantidad = 0

                b_stock_target = get_or_create_branch_stock(target_branch, servicio.producto.id, None, for_update=True)
                stock_previo = b_stock_target.cantidad
                if b_stock_target.cantidad <= 0:
                    b_stock_target.cantidad = 1
                    sync_global_product_stock(servicio.producto.id, None)

                    ajuste = StockAdjustment(
                        product_id=servicio.producto.id,
                        admin_id=current_user.id,
                        branch_id=target_branch,
                        tipo_movimiento=f'Reintegro Soporte Técnico #{servicio.id} a {branch_nom}',
                        stock_anterior=stock_previo,
                        stock_nuevo=b_stock_target.cantidad
                    )
                    db.session.add(ajuste)

                estado_label = "Reparado" if nuevo_estado == 'REPARADO' else "Entregado"
                servicio.producto.observacion = f"[{estado_label.upper()} EN TALLER {datetime.now().strftime('%d/%m/%Y')} - Reintegrado a {branch_nom}]: {solucion or 'Listo para la venta'}"

            elif nuevo_estado == 'NO_REPARABLE':
                for bs in servicio.producto.branch_stocks:
                    bs.cantidad = 0
                sync_global_product_stock(servicio.producto.id, None)
                servicio.producto.observacion = f"[NO REPARABLE EN TALLER {datetime.now().strftime('%d/%m/%Y')}]: {solucion or diagnostico or 'Dado de baja'}"

        # Si viene de garantía y fue reparado o dado de baja, reflejar en garantía
        if servicio.origen == 'GARANTIA' and servicio.garantia:
            if nuevo_estado in ['REPARADO', 'ENTREGADO']:
                nota_rep = f"[REPARADO EN SOPORTE TÉCNICO]: {solucion or 'Listo para inventario o entrega al cliente'}"
                servicio.garantia.admin_notes = f"{servicio.garantia.admin_notes} | {nota_rep}".strip(' |') if servicio.garantia.admin_notes else nota_rep
                if servicio.garantia.estado_equipo_recibido == 'EN_TALLER':
                    servicio.garantia.estado_equipo_recibido = 'PENDIENTE'
            elif nuevo_estado == 'NO_REPARABLE':
                nota_nr = f"[NO REPARABLE EN SOPORTE TÉCNICO]: {solucion or diagnostico or 'Daño irreparable'}"
                servicio.garantia.admin_notes = f"{servicio.garantia.admin_notes} | {nota_nr}".strip(' |') if servicio.garantia.admin_notes else nota_nr
                servicio.garantia.estado_equipo_recibido = 'NO_REPARABLE'

        # Si viene de retoma o está vinculado a una retoma:
        ret = servicio.retoma
        if not ret and (servicio.origen == 'RETOMA' or servicio.imei):
            ret = Retoma.query.filter(
                (Retoma.imei1 == servicio.imei) | (Retoma.imei2 == servicio.imei)
            ).order_by(Retoma.id.desc()).first()
            if ret:
                servicio.retoma_id = ret.id

        if ret:
            ahora_bog = obtener_hora_bogota()
            # Cerrar órdenes duplicadas huérfanas (EN_REVISION en $0 sin solución) del mismo equipo de retoma
            duplicadas = TechnicalService.query.filter(
                TechnicalService.retoma_id == ret.id,
                TechnicalService.id != servicio.id,
                TechnicalService.estado == 'EN_REVISION'
            ).all()
            for dup in duplicadas:
                if (dup.costo_reparacion or 0) == 0 and (dup.precio_cliente or 0) == 0 and not (dup.solucion_aplicada or '').strip():
                    dup.estado = 'ENTREGADO'
                    dup.fecha_salida = ahora_bog
                    dup.resolved_by_id = current_user.id
                    dup.diagnostico_tecnico = f"Orden duplicada cerrada automáticamente al finalizar servicio #{servicio.id}."

            db.session.flush()

            if nuevo_estado in ['REPARADO', 'ENTREGADO']:
                costo_rep_dec = Decimal(str(servicio.costo_reparacion or 0.0))
                servicios_finalizados = TechnicalService.query.filter(
                    TechnicalService.retoma_id == ret.id,
                    TechnicalService.estado.in_(['REPARADO', 'ENTREGADO'])
                ).all()
                total_arreglos = sum((Decimal(str(s_f.costo_reparacion or 0.0)) for s_f in servicios_finalizados), Decimal('0.00'))
                ret.arreglos = total_arreglos
                if not ret.soporte_activo and ret.estado != 'aprobado':
                    ret.estado = 'en_evaluacion'
                if ret.producto_generado:
                    ret.producto_generado.precio_costo = ret.valor_retoma + total_arreglos
                taller_n = servicio.technician.nombre if servicio.technician else 'Taller Técnico'
                fecha_hoy_str = datetime.now().strftime('%d/%m/%Y')
                ret.observaciones = f"[{nuevo_estado} EN TALLER {fecha_hoy_str}]: Retornó de {taller_n}. Costo reparación: ${costo_rep_dec:,.0f} (Total arreglos: ${total_arreglos:,.0f}) | Solución: {solucion or 'Listo para inventario'}. ".replace(',', '.') + (ret.observaciones or '')
            elif nuevo_estado == 'NO_REPARABLE':
                if not ret.soporte_activo and ret.estado != 'aprobado':
                    ret.estado = 'en_evaluacion'
                ret.observaciones = f"[SOPORTE NO REPARABLE {datetime.now().strftime('%d/%m/%Y')}]: {solucion or diagnostico or 'Falla grave irreparable'}. " + (ret.observaciones or '')

    db.session.commit()

    AuditLog.registrar(
        action='ACTUALIZAR_SOPORTE',
        user_id=current_user.id,
        motivo=f'Actualización de servicio #{servicio.id} a estado {nuevo_estado}',
        target_id=servicio.id,
        target_type='TECHNICAL_SERVICE'
    )
    db.session.commit()

    flash('Servicio técnico actualizado correctamente.', 'success')
    return redirect(url_for('support_bp.index'))


@support_bp.route('/<int:id>/eliminar', methods=['POST'])
@support_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
def eliminar_servicio(id):
    """Elimina un registro de soporte técnico validando el PIN / Token Secreto."""
    if current_user.rol not in ['admin', 'coordinador', 'bodega']:
        flash('No tiene permisos para eliminar registros de soporte técnico.', 'danger')
        return redirect(url_for('support_bp.index'))

    token_esperado = os.environ.get('DELETE_TOKEN', '1234').strip()
    token_recibido = request.form.get('token_secreto', '').strip()

    if not token_recibido or token_recibido != token_esperado:
        flash('⚠️ Token secreto / PIN incorrecto o no suministrado. Eliminación rechazada por seguridad.', 'danger')
        return redirect(url_for('support_bp.index'))

    servicio = TechnicalService.query.get_or_404(id)
    equipo_info = f"{servicio.marca or ''} {servicio.modelo or 'Dispositivo'} (IMEI: {servicio.imei or 'N/A'})"

    try:
        if servicio.retoma_id or servicio.retoma:
            ret = servicio.retoma or Retoma.query.get(servicio.retoma_id)
            if ret:
                if ret.estado == 'en_soporte':
                    ret.estado = 'en_evaluacion'
                if ret.observaciones and '[EN TALLER / SOPORTE TÉCNICO]' in ret.observaciones:
                    partes = ret.observaciones.split('[EN TALLER / SOPORTE TÉCNICO]:')
                    if len(partes) > 1:
                        subpartes = partes[1].split('. ', 1)
                        ret.observaciones = subpartes[1] if len(subpartes) > 1 else ''

        if servicio.product_id or servicio.producto:
            prod = servicio.producto or Product.query.get(servicio.product_id)
            if prod and prod.observacion and '[EN TALLER / SOPORTE TÉCNICO]' in prod.observacion:
                prod.observacion = None

        db.session.delete(servicio)
        db.session.commit()

        AuditLog.registrar(
            action='ELIMINAR_SOPORTE',
            user_id=current_user.id,
            motivo=f'Eliminación de servicio técnico #{id} [{equipo_info}] autorizada mediante PIN de seguridad',
            target_id=id,
            target_type='TECHNICAL_SERVICE'
        )
        db.session.commit()

        flash(f'Registro de soporte técnico #{id} ({equipo_info}) eliminado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar el registro de soporte técnico: {str(e)}', 'danger')

    return redirect(url_for('support_bp.index'))
