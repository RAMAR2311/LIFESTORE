"""clients_directory_and_import_batches

Revision ID: 9a4c2e1b7d3f
Revises: 8f2b3c4d5e6f
Create Date: 2026-12-01 16:04:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9a4c2e1b7d3f'
down_revision = '8f2b3c4d5e6f'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = inspector.get_table_names()

    if 'client_import_batches' not in existing_tables:
        op.create_table(
            'client_import_batches',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('archivo', sa.String(length=255), nullable=False),
            sa.Column('total_insertados', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('total_omitidos', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('estado', sa.String(length=20), nullable=False, server_default='activo'),
            sa.Column('usuario_id', sa.Integer(), nullable=True),
            sa.Column('fecha_creacion', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['usuario_id'], ['users.id'], name='fk_client_import_batches_usuario_id'),
            sa.PrimaryKeyConstraint('id')
        )

    if 'clients_directory' not in existing_tables:
        op.create_table(
            'clients_directory',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('documento', sa.String(length=50), nullable=False),
            sa.Column('nombre', sa.String(length=150), nullable=False),
            sa.Column('telefono', sa.String(length=50), nullable=True),
            sa.Column('email', sa.String(length=120), nullable=True),
            sa.Column('direccion', sa.String(length=200), nullable=True),
            sa.Column('origen', sa.String(length=50), nullable=False, server_default='importacion'),
            sa.Column('import_batch_id', sa.Integer(), nullable=True),
            sa.Column('fecha_registro', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['import_batch_id'], ['client_import_batches.id'], name='fk_clients_directory_import_batch_id'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('documento', name='uq_clients_directory_documento')
        )
        with op.batch_alter_table('clients_directory', schema=None) as batch_op:
            batch_op.create_index('ix_clients_directory_documento', ['documento'], unique=True)
            batch_op.create_index('ix_clients_directory_import_batch_id', ['import_batch_id'], unique=False)


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = inspector.get_table_names()

    if 'clients_directory' in existing_tables:
        with op.batch_alter_table('clients_directory', schema=None) as batch_op:
            try:
                batch_op.drop_index('ix_clients_directory_import_batch_id')
            except Exception:
                pass
            try:
                batch_op.drop_index('ix_clients_directory_documento')
            except Exception:
                pass
        op.drop_table('clients_directory')

    if 'client_import_batches' in existing_tables:
        op.drop_table('client_import_batches')
