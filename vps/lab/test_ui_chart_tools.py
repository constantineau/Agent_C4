"""Chart tools on the Lab chart (#388, U3 part B): measure, move marks, waypoints, studies on the chart.

Static checks on the page source (the behaviour runs in tools/lab-web/chart_tools.test.mjs):
the buttons are 44 px, the new styles use tokens only (so Day, Dusk and Night all work), the bar
fits a narrow screen, the words are plain, and every write goes through an existing route.
Run: python3 vps/lab/test_ui_chart_tools.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")


def read(f):
    return open(os.path.join(WEB, f), encoding="utf-8").read()


CSS, CT, HTML = read("styles.css"), read("charttools.js"), read("index.html")
ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(("[OK ] " if cond else "[FAIL] ") + name)


start = CSS.find("/* chart tools (#388")
block = CSS[start:CSS.find("/* end chart tools (#388) */")]
rules = re.sub(r"/\*.*?\*/", "", block, flags=re.S)

print("tap targets and type:")
check("the chart-tool styles are there", start >= 0)
check("buttons are at least 44 px (--tap)", re.search(r"\.ct-btn \{[^}]*min-height: var\(--tap\)", rules))
check("a dragged mark and a waypoint are 44 px to grab",
      'iconSize: [44, 44]' in CT and CT.count('className: "ct-handle"') == 1 and 'className: "ct-wp"' in CT)
check("popup buttons are 44 px", re.search(r"\.ct-pop-btns button \{[^}]*min-height: var\(--tap\)", rules))
check("no font size under the 14 px floor", not re.search(r"font-size:\s*(?:[0-9]|1[0-3])px", rules)
      and not re.search(r"font:[^;]*\b(?:[0-9]|1[0-3])px", rules))

print("themes: tokens only")
check("no hex or rgb colours in the chart-tool styles", not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", rules))
check("map colours are read from the tokens", 'getPropertyValue("--" + name)' in CT)
check("the map redraws when the theme changes", 'addEventListener("c4-theme"' in CT)
check("red is never a study colour (red means act)", '"act"' not in CT and "tone: \"act\"" not in CT)

print("narrow screens:")
check("the bar never covers the zoom buttons", re.search(r"\.ct \{[^}]*width: min\(320px, calc\(100% - 72px\)\)", rules))
check("a phone gets a narrower bar and shorter legend", "@media (max-width: 600px)" in rules
      and ".ct-layers { max-height: 28vh; }" in rules)

print("plain words:")
for bad in ("Pi ", "Orin", "copilot", "Helm %", "AI "):
    check(f"no '{bad.strip()}' in the chart tools", bad not in CT)
check("bearings say they are true", "Bearing is true" in CT and '+ "T")' in CT)
check("the buttons say what they do", ">Measure<" in HTML and ">Move marks<" in HTML)

print("writes go through existing routes:")
check("marks: the course's own save (saveCourse)", "await saveCourse()" in CT and "askModal(" in CT)
check("waypoints: one edit at a time on the race's own route",
      'apiPost("/api/races/" + encodeURIComponent(id) + "/waypoints", edit)' in CT and "only: \"waypoints\"" not in CT)
check("no other write in the chart tools", len(re.findall(r"apiPost\(", CT)) == 1 and "fetch(" not in CT)

print("ALL OK" if ok else "FAILURES")
sys.exit(0 if ok else 1)
