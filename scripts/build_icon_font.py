"""Builds the small icon fonts in src/meetnotes/ui/assets/ from Google's Material Symbols Rounded
(Apache 2.0, https://github.com/google/material-design-icons/tree/master/variablefont).

usage: python scripts/build_icon_font.py <MaterialSymbolsRounded[...].ttf> <...codepoints>
Needs fontTools (dev only). Add an icon: put its name in ICONS (src/meetnotes/ui/icons.py) and rerun.
"""

import json
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from meetnotes.ui.icons import ICONS  # noqa: E402

ttf, codepoints = sys.argv[1], sys.argv[2]
cps = {}
for line in Path(codepoints).read_text().splitlines():
    name, cp = line.split()
    cps[name] = int(cp, 16)
missing = [n for n in ICONS if n not in cps]
if missing:
    sys.exit(f"unknown icons: {missing}")
out = ROOT / "src" / "meetnotes" / "ui" / "assets"
out.mkdir(parents=True, exist_ok=True)
for fill in (0, 1):
    font = TTFont(ttf)
    font = instancer.instantiateVariableFont(font, {"FILL": fill, "wght": 400, "GRAD": 0, "opsz": 24})
    opts = subset.Options()
    opts.layout_features = []      # codepoints only, no ligatures
    opts.name_IDs = ["*"]
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=[cps[n] for n in ICONS])
    sub.subset(font)
    target = out / f"material-symbols-rounded-{'filled' if fill else 'outlined'}.ttf"
    font.save(str(target))
    print(target.name, target.stat().st_size, "bytes")
(out / "material-symbols.json").write_text(json.dumps({n: cps[n] for n in ICONS}, indent=0, sort_keys=True))
print(len(ICONS), "icons")
