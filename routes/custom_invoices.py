from datetime import datetime
from decimal import Decimal, InvalidOperation
import re

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from models import (
    AuditLog,
    Branch,
    ClientDirectory,
    CustomInvoice,
    CustomInvoiceItem,
    Product,
    Sale,
    SaleClient,
    SaleDetail,
    db,
    obtener_hora_bogota,
)
from services.public_links import generar_token_documento, validar_acceso_documento

custom_invoices_bp = Blueprint('custom_invoices_bp', __name__)

DEFAULT_GARANTIA_TEXTO = (
    "Equipos nuevos: Garantía de 1 año. Equipos de exhibición o seminuevos: Garantía de 6 meses. "
    "La remoción, rotura o alteración de los sellos de seguridad de la tienda anula la garantía. "
    "La garantía NO cubre daños ocasionados por golpes, caídas, fisuras, humedad, inmersión en líquidos, "
    "manipulación indebida, pantallas rotas/manchadas o software modificado. Para radicación es "
    "indispensable la presentación de esta factura original. Conforme a la Ley 1480 de 2011."
)


def _exigir_permiso():
    if not current_user.is_authenticated or not current_user.tiene_permiso('facturacion_operador'):
        abort(403)


def _parse_decimal(raw_val, default=Decimal('0')):
    if raw_val is None:
        return default
    txt = str(raw_val).strip().replace('$', '').replace(' ', '')
    if not txt:
        return default
    # Soporta formatos colombianos como "3.500.000" o "3500000" o "3500000.00"
    if '.' in txt and ',' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    elif '.' in txt:
        parts = txt.split('.')
        if all(len(p) == 3 for p in parts[1:]):
            txt = ''.join(parts)
    elif ',' in txt:
        parts = txt.split(',')
        if all(len(p) == 3 for p in parts[1:]):
            txt = ''.join(parts)
        else:
            txt = txt.replace(',', '.')
    try:
        val = Decimal(txt)
        return val if val >= 0 else Decimal('0')
    except (InvalidOperation, ValueError):
        return default


def _parse_int(raw_val, default=1):
    try:
        val = int(str(raw_val).strip())
        return val if val > 0 else default
    except (TypeError, ValueError):
        return default


def _parse_fecha(raw_val):
    if not raw_val:
        return obtener_hora_bogota()
    txt = str(raw_val).strip()
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(txt, fmt)
        except ValueError:
            continue
    return obtener_hora_bogota()


def _siguiente_numero_factura():
    """Genera un consecutivo independiente (FAC-0001...) sin tocar consecutivos reales de ventas."""
    ultimas = CustomInvoice.query.order_by(CustomInvoice.id.desc()).limit(25).all()
    max_num = 0
    for inv in ultimas:
        m = re.search(r'(\d+)$', (inv.numero_factura or '').strip())
        if m:
            max_num = max(max_num, int(m.group(1)))
    if max_num == 0:
        max_num = CustomInvoice.query.count()
    return f"FAC-{max_num + 1:04d}"


def _snapshot_sucursal(branch_obj):
    if not branch_obj:
        return {
            'branch_id': None,
            'emisor_nombre': 'LIFESTORE CELULARES',
            'emisor_nit': '',
            'emisor_direccion': 'Principal',
            'emisor_telefono': '',
            'emisor_resolucion': '',
            'emisor_logo_url': '',
        }
    return {
        'branch_id': branch_obj.id,
        'emisor_nombre': (branch_obj.nombre_comercial or branch_obj.nombre or 'LIFESTORE').upper(),
        'emisor_nit': branch_obj.nit or '',
        'emisor_direccion': branch_obj.direccion or '',
        'emisor_telefono': branch_obj.telefono or '',
        'emisor_resolucion': branch_obj.resolucion_dian or '',
        'emisor_logo_url': branch_obj.logo_url or '',
    }


def _serializar_venta_para_duplicado(sale):
    """Extrae una vista editable de una venta real sin modificar ni acoplar el registro original."""
    emisor = _snapshot_sucursal(sale.branch)
    cliente = sale.cliente

    if sale.pagos and len(sale.pagos) > 0:
        metodo_txt = ' / '.join(
            f"{(p.metodo_pago_cliente or p.metodo_pago or '').title()}: ${int(float(p.monto or 0)):,}".replace(',', '.')
            for p in sale.pagos
        )
    else:
        metodo_txt = (sale.metodo_pago_cliente or sale.metodo_pago or 'Efectivo').title()

    items = []
    for det in sale.detalles:
        prod = det.producto
        if not prod and det.variante and det.variante.producto:
            prod = det.variante.producto

        if prod:
            desc = (prod.nombre or 'Equipo Celular').replace('Externo ', '').replace('Acc. Externo ', '')
            if det.variante and det.variante.nombre_variante:
                desc = f"{desc} - {det.variante.nombre_variante}"
            sku = prod.sku if (prod.sku and not prod.sku.startswith('EXT-')) else ''
            marca = prod.marca or ''
            modelo = prod.modelo_celular or ''
            capacidad = prod.memoria or ''
            color = prod.color or ''
            imei1 = (prod.imei or '').replace('-EXT', '')
            imei2 = (prod.imei2 or '').replace('-EXT', '')
        else:
            desc = (det.nombre_manual or f'Ítem #{det.product_id or "S/N"}').replace('Externo ', '').replace('Acc. Externo ', '')
            sku = ''
            marca = ''
            modelo = ''
            capacidad = ''
            color = ''
            imei1 = ''
            imei2 = ''

        precio_unit = Decimal(str(det.precio_venta_final or 0))
        cant = int(det.cantidad_vendida or 1)
        items.append({
            'cantidad': cant,
            'sku': sku,
            'descripcion': desc,
            'marca': marca,
            'modelo': modelo,
            'capacidad': capacidad,
            'color': color,
            'imei1': imei1,
            'imei2': imei2,
            'precio_unitario': int(precio_unit) if precio_unit == int(precio_unit) else float(precio_unit),
        })

    if not items:
        items.append({
            'cantidad': 1,
            'sku': '',
            'descripcion': '',
            'marca': '',
            'modelo': '',
            'capacidad': '',
            'color': '',
            'imei1': '',
            'imei2': '',
            'precio_unitario': 0,
        })

    return {
        'id': None,
        'numero_factura': _siguiente_numero_factura(),
        'titulo_documento': 'FACTURA DE VENTA',
        'fecha_emision': (sale.fecha_venta or obtener_hora_bogota()).strftime('%Y-%m-%dT%H:%M'),
        **emisor,
        'cliente_nombre': cliente.nombre if cliente else 'Consumidor Final',
        'cliente_documento': cliente.documento if cliente else '222222222222',
        'cliente_telefono': cliente.telefono if cliente else '',
        'cliente_email': cliente.email if cliente else '',
        'cliente_direccion': cliente.direccion if cliente else '',
        'cajero_nombre': sale.vendedor.nombre if sale.vendedor else current_user.nombre,
        'asesor_nombre': sale.asesor.nombre if sale.asesor else '',
        'metodo_pago': metodo_txt,
        'observaciones': sale.observaciones or '',
        'garantia_texto': DEFAULT_GARANTIA_TEXTO,
        'source_sale_id': sale.id,
        'source_numero_factura': sale.numero_factura or f"#{sale.id:05d}",
        'items': items,
    }


def _serializar_factura_existente(inv):
    items = []
    for it in inv.items:
        p_unit = Decimal(str(it.precio_unitario or 0))
        items.append({
            'cantidad': int(it.cantidad or 1),
            'sku': it.sku or '',
            'descripcion': it.descripcion or '',
            'marca': it.marca or '',
            'modelo': it.modelo or '',
            'capacidad': it.capacidad or '',
            'color': it.color or '',
            'imei1': it.imei1 or '',
            'imei2': it.imei2 or '',
            'precio_unitario': int(p_unit) if p_unit == int(p_unit) else float(p_unit),
        })
    return {
        'id': inv.id,
        'numero_factura': inv.numero_factura,
        'titulo_documento': inv.titulo_documento or 'FACTURA DE VENTA',
        'fecha_emision': (inv.fecha_emision or obtener_hora_bogota()).strftime('%Y-%m-%dT%H:%M'),
        'branch_id': inv.branch_id,
        'emisor_nombre': inv.emisor_nombre or '',
        'emisor_nit': inv.emisor_nit or '',
        'emisor_direccion': inv.emisor_direccion or '',
        'emisor_telefono': inv.emisor_telefono or '',
        'emisor_resolucion': inv.emisor_resolucion or '',
        'emisor_logo_url': inv.emisor_logo_url or '',
        'cliente_nombre': inv.cliente_nombre or '',
        'cliente_documento': inv.cliente_documento or '',
        'cliente_telefono': inv.cliente_telefono or '',
        'cliente_email': inv.cliente_email or '',
        'cliente_direccion': inv.cliente_direccion or '',
        'cajero_nombre': inv.cajero_nombre or '',
        'asesor_nombre': inv.asesor_nombre or '',
        'metodo_pago': inv.metodo_pago or 'Efectivo',
        'observaciones': inv.observaciones or '',
        'garantia_texto': inv.garantia_texto or DEFAULT_GARANTIA_TEXTO,
        'source_sale_id': inv.source_sale_id,
        'source_numero_factura': inv.source_numero_factura or '',
        'items': items,
    }


def _guardar_datos_factura(inv, form):
    branch_id_raw = (form.get('branch_id') or '').strip()
    branch_id = int(branch_id_raw) if branch_id_raw.isdigit() else None
    branch_obj = Branch.query.get(branch_id) if branch_id else None

    inv.numero_factura = (form.get('numero_factura') or '').strip() or _siguiente_numero_factura()
    inv.titulo_documento = (form.get('titulo_documento') or '').strip() or 'FACTURA DE VENTA'
    inv.fecha_emision = _parse_fecha(form.get('fecha_emision'))
    inv.branch_id = branch_obj.id if branch_obj else None

    inv.emisor_nombre = (form.get('emisor_nombre') or '').strip() or (
        (branch_obj.nombre_comercial or branch_obj.nombre) if branch_obj else 'LIFESTORE CELULARES'
    )
    inv.emisor_nit = (form.get('emisor_nit') or '').strip()
    inv.emisor_direccion = (form.get('emisor_direccion') or '').strip()
    inv.emisor_telefono = (form.get('emisor_telefono') or '').strip()
    inv.emisor_resolucion = (form.get('emisor_resolucion') or '').strip()
    inv.emisor_logo_url = (form.get('emisor_logo_url') or '').strip() or (branch_obj.logo_url if branch_obj else '')

    inv.cliente_nombre = (form.get('cliente_nombre') or '').strip() or 'Consumidor Final'
    inv.cliente_documento = (form.get('cliente_documento') or '').strip() or '222222222222'
    inv.cliente_telefono = (form.get('cliente_telefono') or '').strip()
    inv.cliente_email = (form.get('cliente_email') or '').strip()
    inv.cliente_direccion = (form.get('cliente_direccion') or '').strip()

    inv.cajero_nombre = (form.get('cajero_nombre') or '').strip() or current_user.nombre
    inv.asesor_nombre = (form.get('asesor_nombre') or '').strip()
    inv.metodo_pago = (form.get('metodo_pago') or '').strip() or 'Efectivo'
    inv.observaciones = (form.get('observaciones') or '').strip()
    inv.garantia_texto = (form.get('garantia_texto') or '').strip() or DEFAULT_GARANTIA_TEXTO

    source_sale_raw = (form.get('source_sale_id') or '').strip()
    inv.source_sale_id = int(source_sale_raw) if source_sale_raw.isdigit() else None
    inv.source_numero_factura = (form.get('source_numero_factura') or '').strip() or None

    # Reconstruir ítems desde arrays del formulario
    descripciones = form.getlist('item_descripcion[]')
    cantidades = form.getlist('item_cantidad[]')
    skus = form.getlist('item_sku[]')
    marcas = form.getlist('item_marca[]')
    modelos = form.getlist('item_modelo[]')
    capacidades = form.getlist('item_capacidad[]')
    colores = form.getlist('item_color[]')
    imeis1 = form.getlist('item_imei1[]')
    imeis2 = form.getlist('item_imei2[]')
    precios = form.getlist('item_precio[]')

    inv.items.clear()
    total = Decimal('0')

    for idx, desc_raw in enumerate(descripciones):
        desc = (desc_raw or '').strip()
        imei1 = (imeis1[idx] if idx < len(imeis1) else '').strip()
        modelo = (modelos[idx] if idx < len(modelos) else '').strip()
        if not desc and not imei1 and not modelo:
            continue
        if not desc:
            desc = modelo or f"Equipo Celular ({imei1})"

        cant = _parse_int(cantidades[idx] if idx < len(cantidades) else 1, default=1)
        precio_unit = _parse_decimal(precios[idx] if idx < len(precios) else 0)
        subtotal = precio_unit * cant
        total += subtotal

        inv.items.append(
            CustomInvoiceItem(
                cantidad=cant,
                sku=(skus[idx] if idx < len(skus) else '').strip(),
                descripcion=desc,
                marca=(marcas[idx] if idx < len(marcas) else '').strip(),
                modelo=modelo,
                capacidad=(capacidades[idx] if idx < len(capacidades) else '').strip(),
                color=(colores[idx] if idx < len(colores) else '').strip(),
                imei1=imei1,
                imei2=(imeis2[idx] if idx < len(imeis2) else '').strip(),
                precio_unitario=precio_unit,
                subtotal=subtotal,
            )
        )

    if not inv.items:
        raise ValueError("Debes agregar al menos un equipo o producto con descripción o IMEI.")

    inv.monto_total = total


@custom_invoices_bp.route('/', methods=['GET'])
@login_required
def index():
    _exigir_permiso()
    q = (request.args.get('q') or '').strip()
    branch_id_raw = (request.args.get('branch_id') or '').strip()
    page = request.args.get('page', 1, type=int)

    query = CustomInvoice.query.options(
        joinedload(CustomInvoice.items),
        joinedload(CustomInvoice.branch),
        joinedload(CustomInvoice.created_by),
    )

    if branch_id_raw.isdigit():
        query = query.filter(CustomInvoice.branch_id == int(branch_id_raw))

    if q:
        term = f"%{q}%"
        query = query.filter(
            or_(
                CustomInvoice.numero_factura.ilike(term),
                CustomInvoice.cliente_nombre.ilike(term),
                CustomInvoice.cliente_documento.ilike(term),
                CustomInvoice.source_numero_factura.ilike(term),
                CustomInvoice.items.any(CustomInvoiceItem.imei1.ilike(term)),
                CustomInvoice.items.any(CustomInvoiceItem.imei2.ilike(term)),
                CustomInvoice.items.any(CustomInvoiceItem.descripcion.ilike(term)),
            )
        )

    paginacion = query.order_by(CustomInvoice.fecha_emision.desc(), CustomInvoice.id.desc()).paginate(
        page=page, per_page=20, error_out=False
    )
    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.nombre.asc()).all()

    return render_template(
        'custom_invoices/index.html',
        facturas=paginacion.items,
        paginacion=paginacion,
        q=q,
        branch_filtro=int(branch_id_raw) if branch_id_raw.isdigit() else None,
        sucursales=sucursales,
    )


@custom_invoices_bp.route('/nueva', methods=['GET', 'POST'])
@login_required
def nueva():
    _exigir_permiso()
    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.nombre.asc()).all()

    if request.method == 'POST':
        inv = CustomInvoice(created_by_id=current_user.id)
        try:
            _guardar_datos_factura(inv, request.form)
            db.session.add(inv)
            db.session.flush()
            AuditLog.registrar(
                action='FACTURA_OPERADOR_CREAR',
                user_id=current_user.id,
                motivo=f"Factura independiente {inv.numero_factura} emitida para {inv.cliente_nombre} ({inv.cliente_documento})",
                target_id=inv.id,
                target_type='CustomInvoice',
                detalles=f"Total: ${int(float(inv.monto_total or 0)):,} | Copia de: {inv.source_numero_factura or 'Nueva'}",
            )
            db.session.commit()
            flash(f'Factura {inv.numero_factura} creada correctamente (no afecta ventas ni inventario).', 'success')
            if request.form.get('accion_post') == 'lista':
                return redirect(url_for('custom_invoices_bp.index'))
            return redirect(url_for('custom_invoices_bp.imprimir', invoice_id=inv.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), 'warning')

    default_branch = None
    if current_user.branch_id:
        default_branch = Branch.query.get(current_user.branch_id)
    if not default_branch and sucursales:
        default_branch = sucursales[0]

    initial_data = {
        'id': None,
        'numero_factura': _siguiente_numero_factura(),
        'titulo_documento': 'FACTURA DE VENTA',
        'fecha_emision': obtener_hora_bogota().strftime('%Y-%m-%dT%H:%M'),
        **_snapshot_sucursal(default_branch),
        'cliente_nombre': '',
        'cliente_documento': '',
        'cliente_telefono': '',
        'cliente_email': '',
        'cliente_direccion': '',
        'cajero_nombre': current_user.nombre,
        'asesor_nombre': '',
        'metodo_pago': 'Efectivo',
        'observaciones': '',
        'garantia_texto': DEFAULT_GARANTIA_TEXTO,
        'source_sale_id': None,
        'source_numero_factura': '',
        'items': [{
            'cantidad': 1,
            'sku': '',
            'descripcion': '',
            'marca': '',
            'modelo': '',
            'capacidad': '',
            'color': '',
            'imei1': '',
            'imei2': '',
            'precio_unitario': 0,
        }],
    }

    return render_template(
        'custom_invoices/form.html',
        data=initial_data,
        sucursales=sucursales,
        modo='crear',
    )


@custom_invoices_bp.route('/duplicar-venta/<int:sale_id>', methods=['GET'])
@login_required
def duplicar_venta(sale_id):
    _exigir_permiso()
    sale = Sale.query.options(
        joinedload(Sale.detalles).joinedload(SaleDetail.producto),
        joinedload(Sale.cliente),
        joinedload(Sale.pagos),
        joinedload(Sale.branch),
        joinedload(Sale.vendedor),
        joinedload(Sale.asesor),
    ).get_or_404(sale_id)

    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.nombre.asc()).all()
    initial_data = _serializar_venta_para_duplicado(sale)
    flash(
        f'Datos cargados desde la venta {initial_data["source_numero_factura"]}. '
        f'Puedes ajustar cualquier campo antes de guardar.',
        'info',
    )
    return render_template(
        'custom_invoices/form.html',
        data=initial_data,
        sucursales=sucursales,
        modo='duplicar_venta',
    )


@custom_invoices_bp.route('/duplicar/<int:invoice_id>', methods=['GET'])
@login_required
def duplicar_factura(invoice_id):
    _exigir_permiso()
    inv = CustomInvoice.query.options(joinedload(CustomInvoice.items)).get_or_404(invoice_id)
    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.nombre.asc()).all()
    initial_data = _serializar_factura_existente(inv)
    initial_data['id'] = None
    initial_data['numero_factura'] = _siguiente_numero_factura()
    initial_data['fecha_emision'] = obtener_hora_bogota().strftime('%Y-%m-%dT%H:%M')
    return render_template(
        'custom_invoices/form.html',
        data=initial_data,
        sucursales=sucursales,
        modo='crear',
    )


@custom_invoices_bp.route('/editar/<int:invoice_id>', methods=['GET', 'POST'])
@login_required
def editar(invoice_id):
    _exigir_permiso()
    inv = CustomInvoice.query.options(joinedload(CustomInvoice.items)).get_or_404(invoice_id)
    sucursales = Branch.query.filter_by(activa=True).order_by(Branch.nombre.asc()).all()

    if request.method == 'POST':
        try:
            _guardar_datos_factura(inv, request.form)
            AuditLog.registrar(
                action='FACTURA_OPERADOR_EDITAR',
                user_id=current_user.id,
                motivo=f"Factura independiente {inv.numero_factura} actualizada",
                target_id=inv.id,
                target_type='CustomInvoice',
                detalles=f"Total: ${int(float(inv.monto_total or 0)):,}",
            )
            db.session.commit()
            flash(f'Factura {inv.numero_factura} actualizada.', 'success')
            if request.form.get('accion_post') == 'lista':
                return redirect(url_for('custom_invoices_bp.index'))
            return redirect(url_for('custom_invoices_bp.imprimir', invoice_id=inv.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), 'warning')

    return render_template(
        'custom_invoices/form.html',
        data=_serializar_factura_existente(inv),
        sucursales=sucursales,
        modo='editar',
    )


@custom_invoices_bp.route('/imprimir/<int:invoice_id>', methods=['GET'])
def imprimir(invoice_id):
    inv = CustomInvoice.query.options(
        joinedload(CustomInvoice.items),
        joinedload(CustomInvoice.branch),
    ).get_or_404(invoice_id)

    token = request.args.get('t')
    if not validar_acceso_documento('custom_invoice', inv.id, token):
        abort(403)
    if current_user.is_authenticated and not token and not current_user.tiene_permiso('facturacion_operador'):
        abort(403)

    public_token = generar_token_documento('custom_invoice', inv.id)
    public_url = url_for('custom_invoices_bp.imprimir', invoice_id=inv.id, t=public_token, _external=True)

    return render_template(
        'custom_invoices/impresion.html',
        invoice=inv,
        public_token=public_token,
        public_url=public_url,
    )


@custom_invoices_bp.route('/eliminar/<int:invoice_id>', methods=['POST'])
@login_required
def eliminar(invoice_id):
    _exigir_permiso()
    inv = CustomInvoice.query.get_or_404(invoice_id)
    num = inv.numero_factura
    db.session.delete(inv)
    AuditLog.registrar(
        action='FACTURA_OPERADOR_ELIMINAR',
        user_id=current_user.id,
        motivo=f"Factura independiente {num} eliminada (sin impacto en ventas reales).",
        target_id=invoice_id,
        target_type='CustomInvoice',
    )
    db.session.commit()
    flash(f'Factura {num} eliminada del módulo de operador.', 'info')
    return redirect(url_for('custom_invoices_bp.index'))


@custom_invoices_bp.route('/api/buscar-venta', methods=['GET'])
@login_required
def api_buscar_venta():
    _exigir_permiso()
    q = (request.args.get('q') or '').strip()
    query = Sale.query.options(
        joinedload(Sale.cliente),
        joinedload(Sale.detalles).joinedload(SaleDetail.producto),
        joinedload(Sale.branch),
    )

    if q:
        term = f"%{q}%"
        filters = [
            Sale.numero_factura.ilike(term),
            Sale.cliente.has(or_(SaleClient.nombre.ilike(term), SaleClient.documento.ilike(term))),
            Sale.detalles.any(
                SaleDetail.producto.has(
                    or_(Product.imei.ilike(term), Product.imei2.ilike(term), Product.nombre.ilike(term))
                )
            ),
        ]
        digits = q.lstrip('#')
        if digits.isdigit():
            filters.append(Sale.id == int(digits))
        query = query.filter(or_(*filters))

    ventas = query.order_by(Sale.id.desc()).limit(15).all()
    resultados = []
    for v in ventas:
        equipos = []
        for det in v.detalles:
            p = det.producto
            if p:
                imei_txt = (p.imei or '').replace('-EXT', '')
                equipos.append(f"{p.nombre} {f'(IMEI {imei_txt})' if imei_txt else ''}".strip())
            elif det.nombre_manual:
                equipos.append(det.nombre_manual)
        resultados.append({
            'id': v.id,
            'numero_factura': v.numero_factura or f"#{v.id:05d}",
            'fecha': v.fecha_venta.strftime('%d/%m/%Y %I:%M %p') if v.fecha_venta else '',
            'sede': v.branch.nombre if v.branch else (v.sucursal or 'Principal'),
            'cliente': v.cliente.nombre if v.cliente else 'Consumidor Final',
            'documento': v.cliente.documento if v.cliente else '222222222222',
            'monto': float(v.monto_total or 0),
            'resumen': ', '.join(equipos[:2]) + (f' (+{len(equipos)-2})' if len(equipos) > 2 else ''),
            'duplicar_url': url_for('custom_invoices_bp.duplicar_venta', sale_id=v.id),
        })
    return jsonify({'ventas': resultados})


@custom_invoices_bp.route('/api/buscar-equipo', methods=['GET'])
@login_required
def api_buscar_equipo():
    _exigir_permiso()
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'equipos': []})
    term = f"%{q}%"
    prods = Product.query.filter(
        Product.tipo_inventario == 'celulares',
        or_(
            Product.imei.ilike(term),
            Product.imei2.ilike(term),
            Product.modelo_celular.ilike(term),
            Product.nombre.ilike(term),
        ),
    ).order_by(Product.id.desc()).limit(12).all()

    return jsonify({
        'equipos': [{
            'id': p.id,
            'sku': p.sku if (p.sku and not p.sku.startswith('EXT-')) else '',
            'descripcion': (p.nombre or '').replace('Externo ', ''),
            'marca': p.marca or '',
            'modelo': p.modelo_celular or '',
            'capacidad': p.memoria or '',
            'color': p.color or '',
            'imei1': (p.imei or '').replace('-EXT', ''),
            'imei2': (p.imei2 or '').replace('-EXT', ''),
            'precio': int(float(p.precio_sugerido or 0)),
        } for p in prods]
    })


@custom_invoices_bp.route('/api/buscar-cliente', methods=['GET'])
@login_required
def api_buscar_cliente():
    _exigir_permiso()
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'clientes': []})
    term = f"%{q}%"
    vistos = set()
    clientes = []

    dir_rows = ClientDirectory.query.filter(
        or_(ClientDirectory.nombre.ilike(term), ClientDirectory.documento.ilike(term), ClientDirectory.telefono.ilike(term))
    ).limit(10).all()
    for c in dir_rows:
        doc = (c.documento or '').strip()
        if doc in vistos:
            continue
        vistos.add(doc)
        clientes.append({
            'nombre': c.nombre,
            'documento': doc,
            'telefono': c.telefono or '',
            'email': c.email or '',
            'direccion': c.direccion or '',
        })

    sale_rows = SaleClient.query.filter(
        or_(SaleClient.nombre.ilike(term), SaleClient.documento.ilike(term), SaleClient.telefono.ilike(term))
    ).order_by(SaleClient.id.desc()).limit(10).all()
    for c in sale_rows:
        doc = (c.documento or '').strip()
        if doc in vistos:
            continue
        vistos.add(doc)
        clientes.append({
            'nombre': c.nombre,
            'documento': doc,
            'telefono': c.telefono or '',
            'email': c.email or '',
            'direccion': c.direccion or '',
        })

    return jsonify({'clientes': clientes[:12]})
