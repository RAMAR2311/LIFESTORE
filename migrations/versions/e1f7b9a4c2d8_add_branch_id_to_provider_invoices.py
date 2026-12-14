"""add_branch_id_to_provider_invoices

Revision ID: e1f7b9a4c2d8
Revises: c3d9a81f2b4e
Create Date: 2026-12-14 16:40:00.000000

"""
import re
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e1f7b9a4c2d8'
down_revision = 'c3d9a81f2b4e'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'provider_invoices' not in inspector.get_table_names():
        return

    cols = [c['name'] for c in inspector.get_columns('provider_invoices')]
    if 'branch_id' not in cols:
        op.add_column('provider_invoices', sa.Column('branch_id', sa.Integer(), nullable=True))
        op.create_index('ix_provider_invoices_branch_id', 'provider_invoices', ['branch_id'], unique=False)
        if bind.dialect.name != 'sqlite':
            op.create_foreign_key(
                'fk_provider_invoices_branch_id',
                'provider_invoices',
                'branches',
                ['branch_id'],
                ['id'],
            )

    # Backfill branch_id desde sales para facturas existentes vinculadas a ventas
    if 'sales' in inspector.get_table_names():
        sales_rows = bind.execute(sa.text("SELECT id, branch_id FROM sales WHERE branch_id IS NOT NULL")).fetchall()
        sale_branch_map = {r[0]: r[1] for r in sales_rows}

        inv_rows = bind.execute(
            sa.text("SELECT id, sale_id, descripcion FROM provider_invoices WHERE branch_id IS NULL")
        ).fetchall()
        for inv_id, sale_id, descripcion in inv_rows:
            resolved_branch_id = None
            if sale_id and sale_id in sale_branch_map:
                resolved_branch_id = sale_branch_map[sale_id]
            elif descripcion:
                m = re.search(r'(?:Venta\s*#?|#)(\d+)', str(descripcion), re.IGNORECASE)
                if m:
                    try:
                        parsed_sid = int(m.group(1))
                        resolved_branch_id = sale_branch_map.get(parsed_sid)
                    except ValueError:
                        pass
            if resolved_branch_id:
                bind.execute(
                    sa.text("UPDATE provider_invoices SET branch_id = :bid WHERE id = :iid"),
                    {'bid': resolved_branch_id, 'iid': inv_id},
                )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'provider_invoices' not in inspector.get_table_names():
        return

    cols = [c['name'] for c in inspector.get_columns('provider_invoices')]
    if 'branch_id' in cols:
        if bind.dialect.name != 'sqlite':
            try:
                op.drop_constraint('fk_provider_invoices_branch_id', 'provider_invoices', type_='foreignkey')
            except Exception:
                pass
        try:
            op.drop_index('ix_provider_invoices_branch_id', table_name='provider_invoices')
        except Exception:
            pass
        op.drop_column('provider_invoices', 'branch_id')
