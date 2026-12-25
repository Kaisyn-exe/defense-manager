"""第六轮学院 Excel 导入、分发导出与独立回读核验包。"""

from .exporter import (
    EXPORT_TEMPLATE_CATALOG,
    ExportOptions,
    default_templates_for_stage,
    export_college_package,
    render_xlsx_print_preview_html,
)
from .importer import (
    compare_excel_files,
    compare_parsed_sources,
    inspect_excel_file,
    parse_excel_sheet,
    parse_pasted_table,
    resolve_major_from_class_text,
)
from .layouts import (
    cn_num_to_int,
    cn_to_group_id,
    get_template_spec,
    group_id_to_cn,
    group_index_from_id,
    group_sort_key,
    int_to_cn_num,
    load_layouts,
)
from .verifier import verify_exported_package

__all__ = [
    "EXPORT_TEMPLATE_CATALOG",
    "ExportOptions",
    "cn_num_to_int",
    "cn_to_group_id",
    "compare_excel_files",
    "compare_parsed_sources",
    "default_templates_for_stage",
    "export_college_package",
    "get_template_spec",
    "group_id_to_cn",
    "group_index_from_id",
    "group_sort_key",
    "inspect_excel_file",
    "int_to_cn_num",
    "load_layouts",
    "parse_excel_sheet",
    "parse_pasted_table",
    "render_xlsx_print_preview_html",
    "resolve_major_from_class_text",
    "verify_exported_package",
]
