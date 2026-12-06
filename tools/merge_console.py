"""Put the new console (web/_parts/console.*) into web/index.html, keeping the intro splash + key vault untouched."""
import pathlib, shutil

WEB = pathlib.Path(__file__).parents[1] / "web"
page = WEB / "index.html"
shutil.copy(page, WEB / "index_before_console.html")          # backup
html = page.read_text(encoding="utf-8")
css, body, js = ((WEB / "_parts" / f"console.{x}").read_text(encoding="utf-8") for x in ("css", "html", "js"))

# 1. styles: append before the first </style>
i = html.index("</style>")
html = html[:i] + css + html[i:]

# 2. layout: replace the old workspace (from its marker up to <script>)
a = html.index("<!-- MAIN CONSOLE WORKSPACE -->")
b = html.index("<script>", a)
html = html[:a] + body + "\n" + html[b:]

# 3. logic: replace the old workspace code (explainer ... bootstrap) and keep the gate code before it
a = html.index("  // Interactive 4-Step Explainer")
end_marker = "  bootstrap();\n})();"
b = html.index(end_marker, a) + len(end_marker)
html = html[:a] + js.strip("\n") + html[b:]

page.write_text(html, encoding="utf-8")
print("merged:", page, len(html), "chars")
