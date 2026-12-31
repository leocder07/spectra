"""Write the JSON Schema of the report file. Run after changing a report field:

python scripts/report_schema.py
"""

import json
from pathlib import Path

from spectra.adapters.report_schema import SCHEMA_FILE, build_report_schema

target = Path(__file__).parent.parent / "docs" / "schemas" / SCHEMA_FILE
target.parent.mkdir(exist_ok=True)
target.write_text(json.dumps(build_report_schema(), indent=2) + "\n", encoding="utf-8")
