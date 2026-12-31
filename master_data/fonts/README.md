# Bundled PDF Fonts (`master_data/fonts/`)

- **Files:** `DejaVuSans.ttf` (Regular) and `DejaVuSans-Bold.ttf` (Bold).
- **License:** Free redistribution permitted under the Bitstream Vera / DejaVu Fonts License (see [`LICENSE_DEJAVU.txt`](LICENSE_DEJAVU.txt)).
- **Why Bundled:**
  - Guarantees identical Arabic + English + numeric rendering in ReportLab (`4.4.4`) across Windows, Linux, Docker, and PythonAnywhere without OS font variance or `Helvetica` fallback boxes.
  - Verified 100% glyph coverage for all Arabic Presentation Forms-B (`U+FE70–U+FEFD`) produced by `arabic-reshaper` + `python-bidi`, as well as Latin characters, digits, and punctuation.
