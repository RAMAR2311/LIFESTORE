from flask import Blueprint, render_template, request, current_app
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from models import db, ServerPayment, obtener_hora_bogota

servidor_bp = Blueprint('servidor_bp', __name__)

MESES_NOMBRES = {
    1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
    5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
    9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
}


@servidor_bp.route('/confirmar-pago', methods=['GET', 'POST'])
def confirmar_pago():
    token = (request.args.get('token') or request.form.get('token') or '').strip()
    monto = current_app.config.get('VALOR_MENSUALIDAD_SERVIDOR', '100.000')

    if not token:
        return render_template(
            'servidor/confirmar_pago.html',
            status='invalid',
            monto=monto
        )

    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        # Sin límite corto de expiración para que el enlace de WhatsApp del mes siga siendo válido
        data = serializer.loads(token, salt='server-payment-salt', max_age=60 * 60 * 24 * 60)
        anio = int(data.get('anio'))
        mes = int(data.get('mes'))
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return render_template(
            'servidor/confirmar_pago.html',
            status='invalid',
            monto=monto
        )

    mes_nombre = MESES_NOMBRES.get(mes, str(mes))
    pago_existente = ServerPayment.query.filter_by(anio=anio, mes=mes, estado='pagado').first()

    if request.method == 'GET':
        if pago_existente:
            return render_template(
                'servidor/confirmar_pago.html',
                status='already_paid',
                anio=anio,
                mes=mes,
                mes_nombre=mes_nombre,
                monto=monto,
                pago=pago_existente
            )
        return render_template(
            'servidor/confirmar_pago.html',
            status='form',
            token=token,
            anio=anio,
            mes=mes,
            mes_nombre=mes_nombre,
            monto=monto,
            error=None
        )

    # POST: Validar PIN del proveedor
    pin_ingresado = (request.form.get('pin') or '').strip()
    pin_esperado = str(current_app.config.get('PIN_CONFIRMACION_SERVIDOR', '9876')).strip()

    if pin_ingresado != pin_esperado:
        return render_template(
            'servidor/confirmar_pago.html',
            status='form',
            token=token,
            anio=anio,
            mes=mes,
            mes_nombre=mes_nombre,
            monto=monto,
            error='🚨 PIN de confirmación incorrecto. Inténtalo nuevamente.'
        )

    try:
        registro = ServerPayment.query.filter_by(anio=anio, mes=mes).first()
        if not registro:
            registro = ServerPayment(
                anio=anio,
                mes=mes,
                estado='pagado',
                fecha_pago=obtener_hora_bogota(),
                observacion='Confirmación automática vía WhatsApp con PIN del Proveedor'
            )
            db.session.add(registro)
        else:
            registro.estado = 'pagado'
            registro.fecha_pago = obtener_hora_bogota()
            registro.observacion = 'Confirmación automática vía WhatsApp con PIN del Proveedor'

        db.session.commit()
        return render_template(
            'servidor/confirmar_pago.html',
            status='success',
            anio=anio,
            mes=mes,
            mes_nombre=mes_nombre,
            monto=monto,
            pago=registro
        )
    except Exception as e:
        db.session.rollback()
        return render_template(
            'servidor/confirmar_pago.html',
            status='form',
            token=token,
            anio=anio,
            mes=mes,
            mes_nombre=mes_nombre,
            monto=monto,
            error=f'Error al registrar confirmación: {str(e)}'
        )
