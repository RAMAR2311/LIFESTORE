import os
from datetime import datetime
import pytz
from werkzeug.utils import secure_filename
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, jsonify, session
from flask_login import login_required, current_user
from models import db, Provider, ProviderInvoice, ProviderPayment, Branch, Expense, Sale, CashShift, obtener_hora_bogota
from decorators import admin_required

def _parse_monto_moneda(raw_val):
    """Convierte un valor formateado con puntos o comas de miles (ej. '1.550.000' o '1550000,00') a float entero limpio."""
    if not raw_val:
        return 0.0
    s = str(raw_val).replace('$', '').strip()
    # Si termina en ,00 o .00 (decimales de Numeric(12,2)), remover esa parte decimal primero
    import re
    s = re.sub(r'[,\.]00$', '', s)
    # Quitar todos los separadores de miles (puntos, comas, espacios)
    digits = re.sub(r'[^\d]', '', s)
    return float(digits) if digits else 0.0

def _obtener_locales_con_saldo():
    """Retorna únicamente los locales comerciales (tipo='tienda', excluyendo bodega) que tengan saldo a favor > 0."""
    hoy = obtener_hora_bogota().date()
    locales_tienda = Branch.query.filter_by(activa=True, tipo='tienda').order_by(Branch.nombre.asc()).all()
    locales_con_saldo = []

    for b in locales_tienda:
        # 1. Saldo del día / turno actual en el local
        turno_abierto = CashShift.query.filter_by(branch_id=b.id, estado='ABIERTA').first()
        base_hoy = float(turno_abierto.base_inicial_efectivo or 0) if turno_abierto else 0.0

        ventas_hoy = db.session.query(db.func.coalesce(db.func.sum(Sale.monto_total), 0)).filter(
            Sale.branch_id == b.id,
            db.func.date(Sale.fecha_venta) == hoy
        ).scalar() or 0

        gastos_hoy = db.session.query(db.func.coalesce(db.func.sum(Expense.monto), 0)).filter(
            Expense.branch_id == b.id,
            db.func.date(Expense.fecha_gasto) == hoy
        ).scalar() or 0

        saldo_hoy = base_hoy + float(ventas_hoy) - float(gastos_hoy)

        # 2. Saldo acumulado histórico de facturación del local
        ventas_total = db.session.query(db.func.coalesce(db.func.sum(Sale.monto_total), 0)).filter(
            Sale.branch_id == b.id
        ).scalar() or 0

        gastos_total = db.session.query(db.func.coalesce(db.func.sum(Expense.monto), 0)).filter(
            Expense.branch_id == b.id
        ).scalar() or 0

        saldo_acumulado = float(ventas_total) - float(gastos_total)
        saldo_disponible = max(saldo_hoy, saldo_acumulado)

        if saldo_disponible > 0:
            b.saldo_disponible = saldo_disponible
            b.saldo_hoy = max(0.0, saldo_hoy)
            locales_con_saldo.append(b)

    return locales_con_saldo

providers_bp = Blueprint('providers_bp', __name__)

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'pdf'}

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def _guardar_comprobante_pago(file, provider_id, comprobante_anterior=None):
    """Guarda el soporte/comprobante de un abono en static/uploads/providers y retorna su ruta relativa a static/."""
    if not file or not file.filename or not allowed_file(file.filename):
        return None
    import uuid
    ext = file.filename.rsplit('.', 1)[1].lower()
    timestamp = datetime.now(pytz.timezone('America/Bogota')).strftime('%Y%m%d%H%M%S')
    filename = f"abono_{provider_id}_{timestamp}_{uuid.uuid4().hex[:6]}.{ext}"
    upload_folder = os.path.join(current_app.static_folder, 'uploads', 'providers')
    os.makedirs(upload_folder, exist_ok=True)
    file.save(os.path.join(upload_folder, filename))

    if comprobante_anterior and str(comprobante_anterior).startswith('uploads/providers/'):
        old_path = os.path.join(current_app.static_folder, comprobante_anterior)
        if os.path.exists(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass
    return f"uploads/providers/{filename}"

def _resolve_provider_scope_branch_id():
    """Retorna el branch_id activo para filtrar cuentas por sede, o None para vista global consolidada."""
    if current_user.rol in ('vendedor', 'bodega', 'vendedor_bodega'):
        if current_user.branch_id:
            return int(current_user.branch_id)
        b_def = Branch.query.filter_by(activa=True).order_by(Branch.id.asc()).first()
        return b_def.id if b_def else 1

    active_b = session.get('active_branch_id')
    if active_b:
        try:
            return int(active_b)
        except (TypeError, ValueError):
            return None
    return None


@providers_bp.route('/')
@login_required
def list_providers():
    if not current_user.tiene_permiso('proveedores'):
        flash('Tu perfil no tiene acceso habilitado a Proveedores.', 'warning')
        return redirect(url_for('celulares_bp.inventario'))

    from sqlalchemy.orm import selectinload, joinedload
    from models import SaleDetail

    scoped_branch_id = _resolve_provider_scope_branch_id()
    scoped_branch = Branch.query.get(scoped_branch_id) if scoped_branch_id else None

    proveedores = Provider.query.options(
        selectinload(Provider.facturas),
        selectinload(Provider.pagos),
        selectinload(Provider.ventas).selectinload(Sale.detalles).joinedload(SaleDetail.producto),
    ).order_by(Provider.nombre.asc()).all()

    saldos_por_proveedor = {}
    for p in proveedores:
        tot_fac, tot_ab, saldo = p.calcular_resumen_sede(scoped_branch_id)
        tot_fac_g, tot_ab_g, saldo_g = p.calcular_resumen_sede(None) if scoped_branch_id is not None else (tot_fac, tot_ab, saldo)
        saldos_por_proveedor[p.id] = {
            'total_facturado': tot_fac,
            'total_abonado': tot_ab,
            'saldo': saldo,
            'total_facturado_global': tot_fac_g,
            'total_abonado_global': tot_ab_g,
            'saldo_global': saldo_g,
        }

    return render_template(
        'providers/list.html',
        proveedores=proveedores,
        saldos_por_proveedor=saldos_por_proveedor,
        scoped_branch_id=scoped_branch_id,
        scoped_branch=scoped_branch,
    )

@providers_bp.route('/crear', methods=['POST'])
@login_required
def create_provider():
    nombre = request.form.get('nombre', '').strip()
    empresa = request.form.get('empresa', '').strip()
    telefono = request.form.get('telefono', '').strip()

    if not nombre:
        flash('El nombre del proveedor es obligatorio.', 'danger')
        return redirect(url_for('providers_bp.list_providers'))

    nuevo_proveedor = Provider(
        nombre=nombre,
        empresa=empresa,
        telefono=telefono
    )
    db.session.add(nuevo_proveedor)
    db.session.commit()
    
    flash('Proveedor registrado exitosamente.', 'success')
    return redirect(url_for('providers_bp.list_providers'))

@providers_bp.route('/api/crear_rapido', methods=['POST'])
@login_required
def create_provider_api():
    nombre = request.form.get('nombre', '').strip()
    empresa = request.form.get('empresa', '').strip()
    telefono = request.form.get('telefono', '').strip()

    if not nombre:
        return jsonify({'success': False, 'message': 'El nombre del proveedor es obligatorio.'}), 400

    existente = Provider.query.filter(Provider.nombre.ilike(nombre)).first()
    if existente:
        return jsonify({
            'success': True,
            'provider': {'id': existente.id, 'nombre': existente.nombre},
            'message': 'El proveedor ya existía.'
        })

    nuevo_proveedor = Provider(
        nombre=nombre,
        empresa=empresa,
        telefono=telefono
    )
    db.session.add(nuevo_proveedor)
    db.session.commit()
    
    return jsonify({
        'success': True,
        'provider': {
            'id': nuevo_proveedor.id,
            'nombre': nuevo_proveedor.nombre
        }
    })

@providers_bp.route('/<int:id>')
@login_required
def detail(id):
    if not current_user.tiene_permiso('proveedores'):
        flash('Tu perfil no tiene acceso habilitado a Proveedores.', 'warning')
        return redirect(url_for('celulares_bp.inventario'))
    from models import Product, SaleDetail, BranchStock, SalePayment
    from sqlalchemy.orm import selectinload, joinedload
    from sqlalchemy import or_

    proveedor = Provider.query.get_or_404(id)
    scoped_branch_id = _resolve_provider_scope_branch_id()
    scoped_branch = Branch.query.get(scoped_branch_id) if scoped_branch_id else None

    facturas_q = ProviderInvoice.query.options(
        joinedload(ProviderInvoice.branch)
    ).filter_by(provider_id=id)
    pagos_q = ProviderPayment.query.options(
        joinedload(ProviderPayment.branch)
    ).filter_by(provider_id=id)

    if scoped_branch_id is not None:
        facturas_q = facturas_q.filter(ProviderInvoice.branch_id == scoped_branch_id)
        pagos_q = pagos_q.filter(ProviderPayment.branch_id == scoped_branch_id)

    facturas = facturas_q.order_by(ProviderInvoice.fecha_factura.desc()).all()
    pagos = pagos_q.order_by(ProviderPayment.fecha_pago.desc()).all()

    total_facturado_vista, total_abonado_vista, saldo_vista = proveedor.calcular_resumen_sede(scoped_branch_id)
    if scoped_branch_id is not None:
        total_facturado_global, total_abonado_global, saldo_global = proveedor.calcular_resumen_sede(None)
    else:
        total_facturado_global, total_abonado_global, saldo_global = (
            total_facturado_vista, total_abonado_vista, saldo_vista
        )

    try:
        # Filtrar productos del proveedor excluyendo copias residuales con -EXT o estado 'Enviado'
        celulares_raw = Product.query.options(
            selectinload(Product.detalles_venta).joinedload(SaleDetail.venta),
            selectinload(Product.branch_stocks),
        ).filter(
            Product.tipo_inventario.in_(['celulares', 'externos']),
            Product.proveedor.ilike(proveedor.nombre.strip()),
            or_(Product.imei == None, ~Product.imei.like('%-EXT')),
            or_(Product.estado_celular == None, Product.estado_celular != 'Enviado')
        ).order_by(Product.fecha_creacion.desc()).all()

        # Mapear ventas asociadas a cada celular (por detalles de venta, ProviderInvoice o por IMEI base)
        celulares = []
        for c in celulares_raw:
            sale_obj = None
            sale_id = None
            if c.detalles_venta and len(c.detalles_venta) > 0:
                sale_obj = c.detalles_venta[0].venta
                sale_id = c.detalles_venta[0].sale_id

            clean_imei = (c.imei or '').replace('-EXT', '').strip()
            inv_match = None
            # 1. Si no lo tiene directamente, buscar en facturas del proveedor generadas con ese IMEI
            if not sale_id and clean_imei and len(clean_imei) >= 6:
                try:
                    inv_q = ProviderInvoice.query.filter(
                        ProviderInvoice.provider_id == id,
                        (ProviderInvoice.numero_factura.ilike(f"%{clean_imei}%") | ProviderInvoice.descripcion.ilike(f"%{clean_imei}%"))
                    )
                    if scoped_branch_id is not None:
                        inv_q = inv_q.filter(ProviderInvoice.branch_id == scoped_branch_id)
                    inv_match = inv_q.first()
                    if inv_match and inv_match.sale_id_detected:
                        sale_id = inv_match.sale_id_detected
                        sale_obj = Sale.query.get(sale_id)
                except Exception:
                    pass

            # 2. Si aún no, buscar si el IMEI estuvo en otro producto vendido (ej. producto externo anterior)
            if not sale_id and clean_imei and len(clean_imei) >= 6:
                try:
                    other_prod = Product.query.options(
                        selectinload(Product.detalles_venta).joinedload(SaleDetail.venta)
                    ).filter(
                        (Product.imei == clean_imei) | (Product.imei == f"{clean_imei}-EXT") | (Product.imei2 == clean_imei),
                        Product.id != c.id
                    ).first()
                    if other_prod and other_prod.detalles_venta and len(other_prod.detalles_venta) > 0:
                        sale_id = other_prod.detalles_venta[0].sale_id
                        sale_obj = other_prod.detalles_venta[0].venta
                except Exception:
                    pass

            if scoped_branch_id is not None:
                en_stock_sede = any(
                    bs.branch_id == scoped_branch_id and (bs.cantidad or 0) > 0
                    for bs in (c.branch_stocks or [])
                )
                vendido_en_sede = bool(sale_obj and sale_obj.branch_id == scoped_branch_id)
                facturado_en_sede = bool(inv_match and inv_match.branch_id == scoped_branch_id)
                if not (en_stock_sede or vendido_en_sede or facturado_en_sede):
                    continue

            c.sale_id_display = sale_id
            celulares.append(c)

    except Exception as err:
        current_app.logger.error(f"Error cargando celulares del proveedor: {err}", exc_info=True)
        celulares = []

    sucursales = _obtener_locales_con_saldo()
    todas_sucursales = Branch.query.filter_by(activa=True).order_by(Branch.tipo.desc(), Branch.nombre.asc()).all()
    active_b_id = scoped_branch_id

    # Consecutivo de referencia sugerido según las facturas mostradas en este alcance
    refs_numericas = [
        int(str(f.numero_factura).strip())
        for f in facturas
        if f.numero_factura and str(f.numero_factura).strip().isdigit()
    ]
    default_ref_factura = str(max(refs_numericas) + 1) if refs_numericas else str(len(facturas) + 1)

    # Ventas asociadas a este proveedor (filtradas por sede cuando aplica)
    ventas_proveedor = []
    default_sale_id = None
    try:
        sale_ids_set = set()
        for f in facturas:
            sid = f.sale_id_detected
            if sid:
                sale_ids_set.add(sid)

        direct_sales_q = Sale.query.filter_by(provider_id=id)
        if scoped_branch_id is not None:
            direct_sales_q = direct_sales_q.filter(Sale.branch_id == scoped_branch_id)
        for s in direct_sales_q.order_by(Sale.id.desc()).limit(25).all():
            sale_ids_set.add(s.id)

        prov_name_clean = (proveedor.nombre or '').strip()
        if prov_name_clean:
            prod_sales_q = db.session.query(Sale.id).join(
                SaleDetail, SaleDetail.sale_id == Sale.id
            ).join(
                Product, Product.id == SaleDetail.product_id
            ).filter(
                Product.proveedor.ilike(prov_name_clean)
            )
            if scoped_branch_id is not None:
                prod_sales_q = prod_sales_q.filter(Sale.branch_id == scoped_branch_id)
            for row in prod_sales_q.order_by(Sale.id.desc()).limit(25).all():
                sale_ids_set.add(row[0])

        pay_sales_q = db.session.query(SalePayment.sale_id).join(
            Sale, Sale.id == SalePayment.sale_id
        ).filter(
            SalePayment.provider_id == id
        )
        if scoped_branch_id is not None:
            pay_sales_q = pay_sales_q.filter(Sale.branch_id == scoped_branch_id)
        for row in pay_sales_q.order_by(SalePayment.sale_id.desc()).limit(25).all():
            if row[0]:
                sale_ids_set.add(row[0])

        if sale_ids_set:
            ventas_q = Sale.query.filter(Sale.id.in_(list(sale_ids_set)))
            if scoped_branch_id is not None:
                ventas_q = ventas_q.filter(Sale.branch_id == scoped_branch_id)
            ventas_proveedor = ventas_q.order_by(Sale.id.desc()).limit(25).all()
            if ventas_proveedor:
                default_sale_id = ventas_proveedor[0].id
    except Exception as err_sales:
        current_app.logger.warning(f"No se pudieron consultar ventas del proveedor {id}: {err_sales}")

    return render_template('providers/detail.html',
                           proveedor=proveedor,
                           facturas=facturas,
                           pagos=pagos,
                           celulares=celulares,
                           sucursales=sucursales,
                           todas_sucursales=todas_sucursales,
                           scoped_branch_id=scoped_branch_id,
                           scoped_branch=scoped_branch,
                           total_facturado_vista=total_facturado_vista,
                           total_abonado_vista=total_abonado_vista,
                           saldo_vista=saldo_vista,
                           total_facturado_global=total_facturado_global,
                           total_abonado_global=total_abonado_global,
                           saldo_global=saldo_global,
                           active_b_id=active_b_id,
                           default_ref_factura=default_ref_factura,
                           default_sale_id=default_sale_id,
                           ventas_proveedor=ventas_proveedor)

@providers_bp.route('/<int:id>/invoice', methods=['POST'])
@login_required
def add_invoice(id):
    if not current_user.tiene_permiso('proveedores'):
        flash('Tu perfil no tiene acceso habilitado a Proveedores.', 'warning')
        return redirect(url_for('celulares_bp.inventario'))

    proveedor = Provider.query.get_or_404(id)
    
    monto_total = _parse_monto_moneda(request.form.get('monto_total', '0'))

    if monto_total <= 0:
        flash('El monto de la factura debe ser mayor a 0.', 'danger')
        return redirect(url_for('providers_bp.detail', id=id))

    numero_factura = request.form.get('numero_factura', '').strip()
    descripcion = request.form.get('descripcion', '').strip()
    
    sale_id_val = request.form.get('sale_id', '').strip()
    sale_id = int(sale_id_val) if sale_id_val and sale_id_val.isdigit() else None
    sale_obj = Sale.query.get(sale_id) if sale_id else None
    if sale_id and not sale_obj:
        flash(f'La Venta / Ticket #{sale_id} no existe en el sistema. Déjalo vacío o selecciona una venta válida.', 'warning')
        return redirect(url_for('providers_bp.detail', id=id))

    # Resolver sede de la factura (estricta para vendedor/bodega; configurable para admin/coordinador)
    if current_user.rol in ('vendedor', 'bodega', 'vendedor_bodega'):
        branch_id = _resolve_provider_scope_branch_id()
        if sale_obj and sale_obj.branch_id and sale_obj.branch_id != branch_id:
            flash(f'La Venta / Ticket #{sale_id} pertenece a otra sede y no puedes vincularla desde tu local.', 'danger')
            return redirect(url_for('providers_bp.detail', id=id))
    else:
        branch_id_raw = request.form.get('branch_id', '').strip()
        if branch_id_raw.isdigit():
            branch_id = int(branch_id_raw)
        elif sale_obj and sale_obj.branch_id:
            branch_id = sale_obj.branch_id
        else:
            branch_id = _resolve_provider_scope_branch_id()

    filename = None
    if 'comprobante' in request.files:
        file = request.files['comprobante']
        if file and file.filename != '' and allowed_file(file.filename):
            ext = file.filename.rsplit('.', 1)[1].lower()
            timestamp = datetime.now(pytz.timezone('America/Bogota')).strftime('%Y%m%d%H%M%S')
            filename = f"prov_{id}_{timestamp}.{ext}"
            
            # Ensure the directory exists
            upload_folder = os.path.join(current_app.static_folder, 'uploads', 'providers')
            os.makedirs(upload_folder, exist_ok=True)
            
            file_path = os.path.join(upload_folder, filename)
            file.save(file_path)

    nueva_factura = ProviderInvoice(
        provider_id=id,
        branch_id=branch_id,
        sale_id=sale_id,
        monto_total=monto_total,
        numero_factura=numero_factura,
        descripcion=descripcion,
        comprobante=filename
    )
    
    db.session.add(nueva_factura)
    db.session.commit()
    
    flash('Factura registrada correctamente.', 'success')
    return redirect(url_for('providers_bp.detail', id=id))

@providers_bp.route('/<int:id>/payment', methods=['POST'])
@login_required
def add_payment(id):
    proveedor = Provider.query.get_or_404(id)
    
    monto_abonado = _parse_monto_moneda(request.form.get('monto_abonado', '0'))

    if monto_abonado <= 0:
        flash('El monto del abono debe ser mayor a 0.', 'danger')
        return redirect(url_for('providers_bp.detail', id=id))

    observacion = request.form.get('observacion', '').strip()
    metodo_pago = request.form.get('metodo_pago', '').strip()
    if not metodo_pago:
        flash('Debes seleccionar el método de pago con el que se realizó el abono.', 'danger')
        return redirect(url_for('providers_bp.detail', id=id))

    branch_id_raw = request.form.get('branch_id', '').strip()
    if current_user.rol != 'admin':
        # Si lo registra desde un Local, se asocia automáticamente a su propio Local
        branch_id = current_user.branch_id
        if not branch_id:
            b_def = Branch.query.filter_by(activa=True, tipo='tienda').order_by(Branch.id.asc()).first()
            branch_id = b_def.id if b_def else None
    else:
        # Si es Admin, debe haber escogido obligatoriamente un Local (tipo='tienda') con saldo a favor
        if not branch_id_raw or not branch_id_raw.isdigit():
            flash('Debes seleccionar el Local (con saldo a favor) de donde salió el dinero del abono.', 'danger')
            return redirect(url_for('providers_bp.detail', id=id))
        branch_id = int(branch_id_raw)

    branch_obj = Branch.query.get(branch_id) if branch_id else None
    if not branch_obj or branch_obj.tipo != 'tienda':
        flash('El abono solo puede salir de un Local comercial que facture (no de Bodega).', 'danger')
        return redirect(url_for('providers_bp.detail', id=id))

    comprobante_rel = None
    if 'comprobante' in request.files:
        f_comp = request.files['comprobante']
        if f_comp and f_comp.filename:
            if not allowed_file(f_comp.filename):
                flash('Formato de comprobante no permitido. Usa PNG, JPG, WEBP o PDF.', 'warning')
                return redirect(url_for('providers_bp.detail', id=id))
            comprobante_rel = _guardar_comprobante_pago(f_comp, id)

    nuevo_pago = ProviderPayment(
        provider_id=id,
        branch_id=branch_id,
        monto_abonado=monto_abonado,
        metodo_pago=metodo_pago,
        observacion=observacion,
        comprobante=comprobante_rel
    )
    
    db.session.add(nuevo_pago)
    db.session.flush()

    # Si el abono se hizo con dinero de un Local / Sede específica, reflejarlo en los Gastos / Arqueo de ese Local
    if branch_obj:
        desc_gasto = f"Abono a Proveedor {proveedor.nombre}"
        if observacion:
            desc_gasto += f": {observacion}"
        desc_gasto += f" (Abono #{nuevo_pago.id})"

        gasto_local = Expense(
            usuario_id=current_user.id,
            tipo_gasto='Gasto Diario',
            categoria='Abono a Proveedor',
            descripcion=desc_gasto[:255],
            monto=monto_abonado,
            metodo_pago=metodo_pago,
            fecha_gasto=nuevo_pago.fecha_pago or obtener_hora_bogota(),
            sucursal=branch_obj.nombre,
            branch_id=branch_obj.id
        )
        db.session.add(gasto_local)
        db.session.flush()
        nuevo_pago.expense_id = gasto_local.id

    # --- INTEGRACIÓN CON BANCOS: DESCONTAR ABONO DEL MÉTODO ESCOGIDO ---
    from services.bank_service import registrar_movimiento_banco
    nombre_prov = proveedor.nombre if proveedor else f'ID {id}'
    sede_txt = f" [Desde: {branch_obj.nombre}]" if branch_obj else " [Caja Mayor]"
    registrar_movimiento_banco(
        codigo_metodo=metodo_pago,
        monto=monto_abonado,
        tipo_movimiento='EGRESO',
        origen='ABONO_PROVEEDOR',
        descripcion=f'Abono a Proveedor: {nombre_prov}{sede_txt} (Abono #{nuevo_pago.id})',
        referencia_id=nuevo_pago.id,
        usuario_id=current_user.id
    )

    db.session.commit()
    
    if branch_obj:
        flash(f'Abono registrado correctamente, descontado de Bancos ({metodo_pago.capitalize()}) y reflejado en el cierre/gastos de {branch_obj.nombre}.', 'success')
    else:
        flash(f'Abono registrado correctamente y descontado de Bancos ({metodo_pago.capitalize()}).', 'success')
    return redirect(url_for('providers_bp.detail', id=id))

@providers_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
@admin_required
def delete_provider(id):
    proveedor = Provider.query.get_or_404(id)
    
    # Delete physical files
    facturas = ProviderInvoice.query.filter_by(provider_id=id).all()
    upload_folder = os.path.join(current_app.static_folder, 'uploads', 'providers')
    for f in facturas:
        if f.comprobante:
            file_path = os.path.join(upload_folder, f.comprobante)
            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except:
                    pass
    
    db.session.delete(proveedor)
    db.session.commit()
    
    flash('Proveedor eliminado correctamente.', 'success')
    return redirect(url_for('providers_bp.list_providers'))

@providers_bp.route('/editar/<int:id>', methods=['POST'])
@login_required
@admin_required
def edit_provider(id):
    proveedor = Provider.query.get_or_404(id)
    nombre = request.form.get('nombre', '').strip()
    empresa = request.form.get('empresa', '').strip()
    telefono = request.form.get('telefono', '').strip()

    if not nombre:
        flash('El nombre del proveedor es obligatorio.', 'danger')
        return redirect(request.referrer or url_for('providers_bp.list_providers'))

    proveedor.nombre = nombre
    proveedor.empresa = empresa
    proveedor.telefono = telefono

    try:
        db.session.commit()
        flash(f'Proveedor "{nombre}" actualizado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el proveedor: {str(e)}', 'danger')

    return redirect(request.referrer or url_for('providers_bp.list_providers'))

@providers_bp.route('/payment/eliminar/<int:payment_id>', methods=['POST'])
@login_required
@admin_required
def delete_payment(payment_id):
    pago = ProviderPayment.query.get_or_404(payment_id)
    provider_id = pago.provider_id
    try:
        from services.bank_service import revertir_movimiento_banco
        revertir_movimiento_banco(origen='ABONO_PROVEEDOR', referencia_id=payment_id)

        if pago.expense_id:
            gasto_asoc = Expense.query.get(pago.expense_id)
            if gasto_asoc:
                db.session.delete(gasto_asoc)

        if pago.comprobante and str(pago.comprobante).startswith('uploads/providers/'):
            comp_path = os.path.join(current_app.static_folder, pago.comprobante)
            if os.path.exists(comp_path):
                try:
                    os.remove(comp_path)
                except OSError:
                    pass

        db.session.delete(pago)
        db.session.commit()
        flash('Abono eliminado correctamente y reversado en Bancos y en el Local.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar el abono: {str(e)}', 'danger')

    return redirect(url_for('providers_bp.detail', id=provider_id))

@providers_bp.route('/invoice/eliminar/<int:invoice_id>', methods=['POST'])
@login_required
@admin_required
def delete_invoice(invoice_id):
    factura = ProviderInvoice.query.get_or_404(invoice_id)
    provider_id = factura.provider_id
    try:
        if factura.comprobante:
            upload_folder = os.path.join(current_app.static_folder, 'uploads', 'providers')
            file_path = os.path.join(upload_folder, factura.comprobante)
            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except:
                    pass

        db.session.delete(factura)
        db.session.commit()
        flash('Factura eliminada correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar la factura: {str(e)}', 'danger')

    return redirect(url_for('providers_bp.detail', id=provider_id))

@providers_bp.route('/invoice/editar/<int:invoice_id>', methods=['POST'])
@login_required
@admin_required
def edit_invoice(invoice_id):
    factura = ProviderInvoice.query.get_or_404(invoice_id)
    provider_id = factura.provider_id

    monto_total = _parse_monto_moneda(request.form.get('monto_total', '0'))

    if monto_total <= 0:
        flash('El monto de la factura debe ser mayor a 0.', 'danger')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    factura.monto_total = monto_total
    factura.numero_factura = request.form.get('numero_factura', '').strip()
    factura.descripcion = request.form.get('descripcion', '').strip()
    
    sale_id_val = request.form.get('sale_id', '').strip()
    sale_id_parsed = int(sale_id_val) if sale_id_val and sale_id_val.isdigit() else None
    sale_obj = Sale.query.get(sale_id_parsed) if sale_id_parsed else None
    if sale_id_parsed and not sale_obj:
        flash(f'La Venta / Ticket #{sale_id_parsed} no existe en el sistema. Déjalo vacío o selecciona una venta válida.', 'warning')
        return redirect(url_for('providers_bp.detail', id=provider_id))
    factura.sale_id = sale_id_parsed

    if 'branch_id' in request.form:
        branch_id_raw = request.form.get('branch_id', '').strip()
        if branch_id_raw.isdigit():
            factura.branch_id = int(branch_id_raw)
        elif branch_id_raw == '':
            factura.branch_id = sale_obj.branch_id if (sale_obj and sale_obj.branch_id) else None

    if 'comprobante' in request.files:
        file = request.files['comprobante']
        if file and file.filename != '' and allowed_file(file.filename):
            ext = file.filename.rsplit('.', 1)[1].lower()
            timestamp = datetime.now(pytz.timezone('America/Bogota')).strftime('%Y%m%d%H%M%S')
            filename = f"prov_{provider_id}_{timestamp}.{ext}"

            upload_folder = os.path.join(current_app.static_folder, 'uploads', 'providers')
            os.makedirs(upload_folder, exist_ok=True)

            if factura.comprobante:
                old_path = os.path.join(upload_folder, factura.comprobante)
                if os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except:
                        pass

            file_path = os.path.join(upload_folder, filename)
            file.save(file_path)
            factura.comprobante = filename

    try:
        db.session.commit()
        flash('Factura actualizada correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar la factura: {str(e)}', 'danger')

    return redirect(url_for('providers_bp.detail', id=provider_id))

@providers_bp.route('/payment/editar/<int:payment_id>', methods=['POST'])
@login_required
def edit_payment(payment_id):
    pago = ProviderPayment.query.get_or_404(payment_id)
    provider_id = pago.provider_id
    proveedor = Provider.query.get(provider_id)

    if current_user.rol in ('vendedor', 'bodega', 'vendedor_bodega'):
        scoped_branch_id = _resolve_provider_scope_branch_id()
        if pago.branch_id != scoped_branch_id:
            flash('No tienes permiso para modificar abonos de otra sede.', 'danger')
            return redirect(url_for('providers_bp.detail', id=provider_id))

    monto_abonado = _parse_monto_moneda(request.form.get('monto_abonado', '0'))

    if monto_abonado <= 0:
        flash('El monto del abono debe ser mayor a 0.', 'danger')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    observacion = request.form.get('observacion', '').strip()
    metodo_pago = request.form.get('metodo_pago', pago.metodo_pago or 'efectivo').strip()
    branch_id_raw = request.form.get('branch_id', '').strip()
    if current_user.rol != 'admin' and current_user.branch_id:
        branch_id = current_user.branch_id
    else:
        if not branch_id_raw or not branch_id_raw.isdigit():
            flash('Debes seleccionar el Local de donde salió el dinero del abono.', 'danger')
            return redirect(url_for('providers_bp.detail', id=provider_id))
        branch_id = int(branch_id_raw)

    branch_obj = Branch.query.get(branch_id) if branch_id else None
    if not branch_obj or branch_obj.tipo != 'tienda':
        flash('El abono solo puede asignarse a un Local comercial que facture (no a Bodega).', 'danger')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    pago.monto_abonado = monto_abonado
    pago.observacion = observacion
    pago.metodo_pago = metodo_pago
    pago.branch_id = branch_id

    if 'comprobante' in request.files:
        f_comp = request.files['comprobante']
        if f_comp and f_comp.filename:
            if not allowed_file(f_comp.filename):
                flash('Formato de comprobante no permitido. Usa PNG, JPG, WEBP o PDF.', 'warning')
                return redirect(url_for('providers_bp.detail', id=provider_id))
            nuevo_comp = _guardar_comprobante_pago(f_comp, provider_id, pago.comprobante)
            if nuevo_comp:
                pago.comprobante = nuevo_comp

    try:
        # Sincronizar o crear/eliminar el Gasto del Local asociado para que se refleje en el Arqueo y Cierre de ese Local
        desc_gasto = f"Abono a Proveedor {proveedor.nombre if proveedor else ''}".strip()
        if observacion:
            desc_gasto += f": {observacion}"
        desc_gasto += f" (Abono #{pago.id})"

        if branch_obj:
            gasto_local = Expense.query.get(pago.expense_id) if pago.expense_id else None
            if not gasto_local:
                gasto_local = Expense(
                    usuario_id=current_user.id,
                    tipo_gasto='Gasto Diario',
                    categoria='Abono a Proveedor',
                    descripcion=desc_gasto[:255],
                    monto=monto_abonado,
                    metodo_pago=metodo_pago,
                    fecha_gasto=pago.fecha_pago or obtener_hora_bogota(),
                    sucursal=branch_obj.nombre,
                    branch_id=branch_obj.id
                )
                db.session.add(gasto_local)
                db.session.flush()
                pago.expense_id = gasto_local.id
            else:
                gasto_local.tipo_gasto = 'Gasto Diario'
                gasto_local.categoria = 'Abono a Proveedor'
                gasto_local.descripcion = desc_gasto[:255]
                gasto_local.monto = monto_abonado
                gasto_local.metodo_pago = metodo_pago
                gasto_local.sucursal = branch_obj.nombre
                gasto_local.branch_id = branch_obj.id
        else:
            if pago.expense_id:
                gasto_local = Expense.query.get(pago.expense_id)
                if gasto_local:
                    db.session.delete(gasto_local)
                pago.expense_id = None

        # Actualizar movimiento en Bancos (revertir anterior y registrar actualizado)
        from services.bank_service import revertir_movimiento_banco, registrar_movimiento_banco
        revertir_movimiento_banco(origen='ABONO_PROVEEDOR', referencia_id=pago.id)
        nombre_prov = proveedor.nombre if proveedor else f'ID {provider_id}'
        sede_txt = f" [Desde: {branch_obj.nombre}]" if branch_obj else " [Caja Mayor]"
        registrar_movimiento_banco(
            codigo_metodo=metodo_pago,
            monto=monto_abonado,
            tipo_movimiento='EGRESO',
            origen='ABONO_PROVEEDOR',
            descripcion=f'Abono a Proveedor: {nombre_prov}{sede_txt} (Abono #{pago.id})',
            referencia_id=pago.id,
            usuario_id=current_user.id
        )

        db.session.commit()
        if branch_obj:
            flash(f'Abono actualizado y vinculado a {branch_obj.nombre} (se verá reflejado en su Arqueo y Cierre de Caja).', 'success')
        else:
            flash('Abono actualizado correctamente (Caja Mayor / Global).', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el abono: {str(e)}', 'danger')

    return redirect(url_for('providers_bp.detail', id=provider_id))


@providers_bp.route('/payment/<int:payment_id>/comprobante', methods=['POST'])
@login_required
def upload_payment_receipt(payment_id):
    """Permite adjuntar o reemplazar únicamente la imagen/PDF de comprobante a cualquier abono (nuevo o antiguo)."""
    pago = ProviderPayment.query.get_or_404(payment_id)
    provider_id = pago.provider_id

    if current_user.rol in ('vendedor', 'bodega', 'vendedor_bodega'):
        scoped_branch_id = _resolve_provider_scope_branch_id()
        if pago.branch_id != scoped_branch_id:
            flash('No tienes permiso para modificar comprobantes de otra sede.', 'danger')
            return redirect(url_for('providers_bp.detail', id=provider_id))

    if 'comprobante' not in request.files:
        flash('Debes seleccionar un archivo de comprobante.', 'warning')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    f_comp = request.files['comprobante']
    if not f_comp or not f_comp.filename:
        flash('No seleccionaste ninguna imagen o PDF.', 'warning')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    if not allowed_file(f_comp.filename):
        flash('Formato no válido. Adjunta PNG, JPG, WEBP o PDF.', 'danger')
        return redirect(url_for('providers_bp.detail', id=provider_id))

    try:
        nuevo_comp = _guardar_comprobante_pago(f_comp, provider_id, pago.comprobante)
        if nuevo_comp:
            pago.comprobante = nuevo_comp
            db.session.commit()
            flash('Comprobante del abono adjuntado correctamente.', 'success')
        else:
            flash('No se pudo procesar el archivo seleccionado.', 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al guardar el comprobante: {str(e)}', 'danger')

    return redirect(url_for('providers_bp.detail', id=provider_id))
