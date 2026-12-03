"""add_sale_observaciones

Revision ID: c3d9a81f2b4e
Revises: 9a4c2e1b7d3f
Create Date: 2026-12-03 16:25:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3d9a81f2b4e'
down_revision = '9a4c2e1b7d3f'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'sales' in inspector.get_table_names():
        cols = [c['name'] for c in inspector.get_columns('sales')]
        if 'observaciones' not in cols:
            op.add_column('sales', sa.Column('observaciones', sa.Text(), nullable=True))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'sales' in inspector.get_table_names():
        cols = [c['name'] for c in inspector.get_columns('sales')]
        if 'observaciones' in cols:
            op.drop_column('sales', 'observaciones')
