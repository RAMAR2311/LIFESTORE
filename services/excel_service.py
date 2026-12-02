"""Utilidad compartida para construir archivos Excel (.xlsx) estilizados en memoria."""
import io


def build_excel_workbook_bytes(sheet_title, headers, rows, text_cols=(), currency_cols=()):
    """Genera un archivo .xlsx en memoria con encabezado estilizado, auto-filtro y formato de columnas."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(sheet_title or 'Datos')[:31]

    ws.append(headers)

    header_fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    header_font = Font(color='FFFFFF', bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')

    text_set = set(text_cols or ())
    currency_set = set(currency_cols or ())

    for row_vals in rows:
        ws.append(row_vals)
        row_num = ws.max_row
        for col_idx in text_set:
            ws.cell(row=row_num, column=col_idx).number_format = '@'
        for col_idx in currency_set:
            ws.cell(row=row_num, column=col_idx).number_format = '#,##0'

    ws.freeze_panes = 'A2'
    if rows:
        ws.auto_filter.ref = ws.dimensions

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for c in col:
            val_len = len(str(c.value if c.value is not None else ''))
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 42)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output
