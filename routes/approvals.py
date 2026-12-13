from decimal import Decimal, InvalidOperation
from flask import Blueprint, request, jsonify, make_response
from flask_login import login_required, current_user
from models import db, PriceApproval, obtener_hora_bogota

approvals_bp = Blueprint('approvals_bp', __name__)


def _usuario_puede_aprobar(user):
    """Retorna True si el usuario es Administrador o tiene permiso explícito de 'aprobaciones'."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'rol', None) == 'admin':
        return True
    return hasattr(user, 'tiene_permiso') and user.tiene_permiso('aprobaciones')


def _parse_monto_approval(val):
    """Convierte montos numéricos o formateados con puntos/pesos ($1.850.000) a Decimal."""
    if val is None or val == '':
        return None
    if isinstance(val, (int, float, Decimal)):
        return Decimal(str(val))
    s = str(val).replace('$', '').replace(' ', '').strip()
    if '.' in s and ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif '.' in s:
        partes = s.split('.')
        if all(len(p) == 3 for p in partes[1:]):
            s = ''.join(partes)
    elif ',' in s:
        partes = s.split(',')
        if all(len(p) == 3 for p in partes[1:]):
            s = ''.join(partes)
        else:
            s = s.replace(',', '.')
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        solo_dig = ''.join(c for c in str(val) if c.isdigit())
        return Decimal(solo_dig) if solo_dig else None


def _json_no_cache(payload, status=200):
    resp = make_response(jsonify(payload), status)
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    return resp


@approvals_bp.route('/api/precio/solicitar', methods=['POST'])
@login_required
def solicitar_aprobacion():
    """Crea una solicitud de aprobación de precio por debajo del mínimo sugerido."""
    data = request.get_json(silent=True) or {}
    raw_prod_id = data.get('product_id')
    raw_var_id = data.get('variant_id')
    precio_original = _parse_monto_approval(data.get('precio_original'))
    precio_solicitado = _parse_monto_approval(data.get('precio_solicitado'))

    try:
        product_id = int(raw_prod_id) if raw_prod_id not in (None, '', 'null') else None
    except (TypeError, ValueError):
        product_id = None

    try:
        variant_id = int(raw_var_id) if raw_var_id not in (None, '', 'null') else None
    except (TypeError, ValueError):
        variant_id = None

    if not product_id or precio_original is None or precio_solicitado is None:
        return _json_no_cache({'success': False, 'error': 'Faltan datos obligatorios para la solicitud.'}, 400)

    if precio_solicitado < 0:
        return _json_no_cache({'success': False, 'error': 'El precio solicitado no puede ser negativo.'}, 400)

    # Cancelar solicitudes previas pendientes del mismo vendedor para el mismo producto/variante
    pendientes = PriceApproval.query.filter_by(
        vendedor_id=current_user.id,
        product_id=product_id,
        variant_id=variant_id,
        estado='pendiente'
    ).all()

    for p in pendientes:
        p.estado = 'cancelada'

    nueva = PriceApproval(
        vendedor_id=current_user.id,
        product_id=product_id,
        variant_id=variant_id,
        precio_original=precio_original,
        precio_solicitado=precio_solicitado,
        estado='pendiente'
    )
    db.session.add(nueva)
    db.session.commit()

    return _json_no_cache({
        'success': True,
        'solicitud_id': nueva.id,
        'mensaje': 'Solicitud enviada al administrador.'
    })


@approvals_bp.route('/api/precio/estado/<int:id>', methods=['GET'])
@login_required
def estado_aprobacion(id):
    """Endpoint de polling para el cajero (POS). Verifica si el admin ya resolvió la solicitud."""
    solicitud = PriceApproval.query.get(id)
    if not solicitud:
        return _json_no_cache({'error': 'Solicitud no encontrada'}, 404)

    if solicitud.vendedor_id != current_user.id and not _usuario_puede_aprobar(current_user):
        return _json_no_cache({'error': 'No tienes permiso'}, 403)

    return _json_no_cache({
        'estado': solicitud.estado,
        'precio_aprobado': str(solicitud.precio_aprobado) if solicitud.precio_aprobado else None,
        'motivo_rechazo': solicitud.motivo_rechazo
    })


@approvals_bp.route('/api/aprobaciones/pendientes', methods=['GET'])
@login_required
def listar_pendientes():
    """Endpoint de polling para el Administrador o usuario autorizado en aprobaciones."""
    if not _usuario_puede_aprobar(current_user):
        return _json_no_cache({'error': 'Acceso denegado'}, 403)

    pendientes = PriceApproval.query.filter_by(estado='pendiente').order_by(PriceApproval.fecha_solicitud.asc()).all()

    resultados = []
    for p in pendientes:
        v_obj = p.vendedor
        sede_nombre = 'Sede Principal'
        if v_obj:
            if getattr(v_obj, 'branch', None) and v_obj.branch.nombre:
                sede_nombre = v_obj.branch.nombre
            elif getattr(v_obj, 'sucursal', None):
                sede_nombre = v_obj.sucursal
        prod_obj = p.product
        resultados.append({
            'id': p.id,
            'vendedor': v_obj.nombre if v_obj else 'Desconocido',
            'sucursal': sede_nombre,
            'producto': prod_obj.nombre if prod_obj else 'Producto N/A',
            'sku': prod_obj.sku if prod_obj else '',
            'imei': prod_obj.imei if (prod_obj and prod_obj.imei) else '',
            'precio_original': str(p.precio_original),
            'precio_solicitado': str(p.precio_solicitado),
            'fecha_solicitud': p.fecha_solicitud.strftime('%H:%M:%S')
        })

    return _json_no_cache({'pendientes': resultados, 'total': len(resultados)})


@approvals_bp.route('/api/aprobaciones/<int:id>/aprobar', methods=['POST'])
@login_required
def aprobar_solicitud(id):
    if not _usuario_puede_aprobar(current_user):
        return _json_no_cache({'success': False, 'error': 'Acceso denegado'}, 403)

    solicitud = PriceApproval.query.get(id)
    if not solicitud or solicitud.estado != 'pendiente':
        return _json_no_cache({'success': False, 'error': 'Solicitud no válida o ya fue procesada'}, 400)

    data = request.get_json(silent=True) or {}
    precio_aprobado = _parse_monto_approval(data.get('precio_aprobado'))
    if precio_aprobado is None:
        precio_aprobado = Decimal(str(solicitud.precio_solicitado))

    if precio_aprobado <= 0:
        return _json_no_cache({'success': False, 'error': 'El precio aprobado debe ser mayor a 0'}, 400)

    solicitud.precio_aprobado = precio_aprobado
    solicitud.estado = 'aprobado'
    solicitud.admin_id = current_user.id
    solicitud.fecha_resolucion = obtener_hora_bogota()

    from models import AuditLog
    AuditLog.registrar(
        action='APROBACION_PRECIO_MINIMO',
        user_id=current_user.id,
        motivo=f'Aprobación de precio especial ${float(precio_aprobado):,.2f} (Precio Original/Mínimo: ${float(solicitud.precio_original):,.2f}) para "{solicitud.product.nombre if solicitud.product else "Producto"}". Solicitado por: {solicitud.vendedor.nombre if solicitud.vendedor else "Asesor"}',
        target_id=solicitud.id,
        target_type='DISCOUNT_APPROVAL'
    )
    db.session.commit()

    return _json_no_cache({'success': True, 'mensaje': 'Aprobada'})


@approvals_bp.route('/api/aprobaciones/<int:id>/rechazar', methods=['POST'])
@login_required
def rechazar_solicitud(id):
    if not _usuario_puede_aprobar(current_user):
        return _json_no_cache({'success': False, 'error': 'Acceso denegado'}, 403)

    solicitud = PriceApproval.query.get(id)
    if not solicitud or solicitud.estado != 'pendiente':
        return _json_no_cache({'success': False, 'error': 'Solicitud no válida o ya fue procesada'}, 400)

    data = request.get_json(silent=True) or {}
    motivo = (data.get('motivo') or 'Precio no autorizado.').strip() or 'Precio no autorizado.'

    solicitud.estado = 'rechazado'
    solicitud.motivo_rechazo = motivo
    solicitud.admin_id = current_user.id
    solicitud.fecha_resolucion = obtener_hora_bogota()

    from models import AuditLog
    AuditLog.registrar(
        action='RECHAZO_PRECIO_MINIMO',
        user_id=current_user.id,
        motivo=f'Rechazo de descuento para "{solicitud.product.nombre if solicitud.product else "Producto"}". Motivo: {motivo}',
        target_id=solicitud.id,
        target_type='DISCOUNT_APPROVAL'
    )
    db.session.commit()

    return _json_no_cache({'success': True, 'mensaje': 'Rechazada'})
