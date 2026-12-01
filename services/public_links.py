"""Helpers para generar y validar enlaces públicos firmados de facturas y tickets para WhatsApp."""
from flask import current_app
from flask_login import current_user
from itsdangerous import URLSafeSerializer, BadSignature

PUBLIC_DOC_SALT = 'lifestore-public-doc-v1'


def generar_token_documento(kind: str, doc_id: int) -> str:
    serializer = URLSafeSerializer(current_app.config['SECRET_KEY'])
    return serializer.dumps({'kind': kind, 'id': int(doc_id)}, salt=PUBLIC_DOC_SALT)


def validar_acceso_documento(kind: str, doc_id: int, token: str | None) -> bool:
    if current_user.is_authenticated:
        return True
    if not token:
        return False
    try:
        serializer = URLSafeSerializer(current_app.config['SECRET_KEY'])
        data = serializer.loads(token, salt=PUBLIC_DOC_SALT)
        return (
            isinstance(data, dict)
            and data.get('kind') == kind
            and int(data.get('id', 0)) == int(doc_id)
        )
    except (BadSignature, ValueError, TypeError):
        return False
