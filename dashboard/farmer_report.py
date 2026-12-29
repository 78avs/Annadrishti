"""One PDF a farmer can read: what was checked, what was found, and where to look."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from fpdf import FPDF

from scanned_area import Coverage, acres

COLOURS = [(200, 50, 45), (225, 130, 20), (130, 80, 190), (30, 110, 190), (150, 95, 50), (190, 45, 130)]
INK, MUTED, LINE = (35, 40, 45), (105, 112, 120), (205, 210, 215)
SCANNED, FIELD_LINE = (205, 232, 208), (60, 130, 75)
MAX_SPOTS, MAX_PICTURES = 40, 12


def _text(value: Any) -> str:
    """The built-in PDF fonts only cover Western European characters."""
    return str(value).encode("latin-1", "replace").decode("latin-1")


class _Report(FPDF):
    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("Helvetica", size=8)
        self.set_text_color(*MUTED)
        self.cell(0, 5, f"AnnaDrishti crop survey    Page {self.page_no()} of {{nb}}", align="C")

    def heading(self, text: str, keep_with: float = 16) -> None:
        if self.will_page_break(11 + keep_with):
            self.add_page()
        self.ln(3)
        self.set_font("Helvetica", "B", 13)
        self.set_text_color(*INK)
        self.cell(0, 8, _text(text), new_x="LMARGIN", new_y="NEXT")

    def body(self, text: str, size: int = 10, colour: tuple[int, int, int] = INK) -> None:
        self.set_font("Helvetica", size=size)
        self.set_text_color(*colour)
        self.multi_cell(0, size * 0.5, _text(text), new_x="LMARGIN", new_y="NEXT")

    def marker(self, x: float, y: float, number: int, colour: tuple[int, int, int]) -> None:
        self.set_fill_color(*colour)
        self.set_draw_color(255, 255, 255)
        self.set_line_width(0.3)
        self.circle(x, y, 2.6, style="DF")
        self.set_font("Helvetica", "B", 7)
        self.set_text_color(255, 255, 255)
        self.set_xy(x - 4, y - 2)
        self.cell(8, 4, str(number), align="C")


def result_message(spots: list[dict[str, Any]], detection: str) -> tuple[str, str]:
    """Headline and explanation. It never suggests a healthy crop unless detection ran throughout."""
    if spots:
        confirmed = sum(s["verified"] for s in spots)
        note = f"{confirmed} confirmed by a person, {len(spots) - confirmed} not yet checked by a person."
        if detection != "full":
            note += " Disease checking may not have covered every photo, so there could be more."
        return f"{len(spots)} possible problem spot{'s' if len(spots) != 1 else ''} found", note
    if detection == "full":
        return "No disease spots found", ("The survey photos were checked and no disease was recognised. "
                                           "Early or hidden disease can be missed, so keep checking the field as usual.")
    if detection == "partial":
        return "Result incomplete", "Some of this survey was not checked, or was too dark to check. Do not treat this as a healthy result."
    if detection == "dark":
        return "Photos too dark to check", ("The survey photos were too dark to show disease. This report says nothing about "
                                            "crop health. Repeat the survey in bright daylight.")
    if detection == "off":
        return "Not checked for disease", "Photos were taken, but disease checking was switched off. This report says nothing about crop health."
    return "Result not confirmed", "There is no record that disease checking was running. Do not treat this as a healthy result."


def _map(pdf: _Report, cover: Coverage, spots: list[dict[str, Any]], colours: dict[str, tuple[int, int, int]]) -> None:
    points = [s["xy"] for s in spots if s["xy"]]
    bounds = [g.bounds for g in (cover.scanned, cover.field) if g is not None and not g.is_empty]
    bounds += [(x, y, x, y) for x, y in points]
    if not bounds:
        return
    minx, miny = min(b[0] for b in bounds), min(b[1] for b in bounds)
    maxx, maxy = max(b[2] for b in bounds), max(b[3] for b in bounds)
    width, height, pad = pdf.epw, 86, 7
    pdf.heading("Field map", keep_with=height + 8)
    left, top = pdf.l_margin, pdf.get_y()
    scale = min((width - 2 * pad) / max(maxx - minx, 1), (height - 2 * pad) / max(maxy - miny, 1))
    ox = left + (width - (maxx - minx) * scale) / 2
    oy = top + (height + (maxy - miny) * scale) / 2

    def place(x: float, y: float) -> tuple[float, float]:
        return ox + (x - minx) * scale, oy - (y - miny) * scale

    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.2)
    pdf.rect(left, top, width, height)
    for part in getattr(cover.scanned, "geoms", [cover.scanned]):
        if part.geom_type != "Polygon" or part.is_empty:
            continue
        pdf.set_fill_color(*SCANNED)
        pdf.polygon([place(*p) for p in part.exterior.coords], style="F")
        pdf.set_fill_color(255, 255, 255)
        for hole in part.interiors:
            pdf.polygon([place(*p) for p in hole.coords], style="F")
    if cover.field is not None:
        pdf.set_draw_color(*FIELD_LINE)
        pdf.set_line_width(0.7)
        pdf.polygon([place(*p) for p in cover.field.exterior.coords], style="D")
    for spot in reversed(spots):
        if spot["xy"]:
            pdf.marker(*place(*spot["xy"]), spot["number"], colours[spot["class_name"]])
    # Scale bar and north arrow.
    metres = next((m for m in (500, 200, 100, 50, 20, 10, 5) if m * scale <= 45), 2)
    pdf.set_draw_color(*INK)
    pdf.set_line_width(0.5)
    pdf.line(left + 5, top + height - 4, left + 5 + metres * scale, top + height - 4)
    pdf.set_text_color(*INK)
    pdf.set_font("Helvetica", size=8)
    pdf.text(left + 5, top + height - 5.5, f"{metres} m")
    pdf.line(left + width - 7, top + 13, left + width - 7, top + 6)
    pdf.line(left + width - 7, top + 6, left + width - 8.5, top + 8.5)
    pdf.line(left + width - 7, top + 6, left + width - 5.5, top + 8.5)
    pdf.text(left + width - 8, top + 17, "N")
    pdf.set_y(top + height + 2)
    pdf.body("Green line: field edge. Light green: area the drone photographed. White inside the field: not photographed. "
             "Numbers: spots listed below.", 8, MUTED)


def _spots(pdf: _Report, spots: list[dict[str, Any]], colours: dict[str, tuple[int, int, int]], thumb_dir: Path) -> None:
    pdf.heading("Where to look")
    pdf.body("Tap a location to open it in Google Maps. Positions can be a few metres out, so look around each spot.", 9, MUTED)
    pdf.ln(2)
    pdf.set_font("Helvetica", size=9)
    pdf.set_text_color(*INK)
    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.2)
    pdf.set_fill_color(255, 255, 255)  # the table reuses the last marker colour otherwise
    with pdf.table(col_widths=(10, 48, 30, 40, 52), line_height=6, text_align=("CENTER", "LEFT", "CENTER", "LEFT", "LEFT")) as table:
        table.row(["No.", "Possible problem", "Photos", "Checked", "Location"])
        for s in spots[:MAX_SPOTS]:
            row = table.row()
            row.cell(str(s["number"]))
            row.cell(_text(s["class_name"]))
            row.cell(str(s["photos"]))
            row.cell("Yes, by a person" if s["verified"] else "Not yet")
            if s["xy"]:
                place = f"{s['lat']:.6f},{s['lon']:.6f}"
                row.cell(place.replace(",", ", "), link=f"https://www.google.com/maps/search/?api=1&query={place}")
            else:
                row.cell("Not recorded")
    if len(spots) > MAX_SPOTS:
        pdf.body(f"{len(spots) - MAX_SPOTS} more spots are in the dashboard's detection CSV.", 9, MUTED)

    pictures = [(s, thumb_dir / s["thumb_file"]) for s in spots if s["thumb_file"] and (thumb_dir / s["thumb_file"]).is_file()]
    if not pictures:
        return
    size, gap, tall = (pdf.epw - 8) / 3, 4, 34
    pdf.heading("Photos", keep_with=tall + 9)
    for start in range(0, len(pictures[:MAX_PICTURES]), 3):
        if pdf.will_page_break(tall + 9):
            pdf.add_page()
        top = pdf.get_y()
        for column, (spot, path) in enumerate(pictures[start:min(start + 3, MAX_PICTURES)]):
            x = pdf.l_margin + column * (size + gap)
            pdf.image(str(path), x, top, size, tall, keep_aspect_ratio=True)
            pdf.marker(x + 4, top + 4, spot["number"], colours[spot["class_name"]])
            pdf.set_xy(x, top + tall)
            pdf.set_font("Helvetica", size=8)
            pdf.set_text_color(*INK)
            pdf.cell(size, 5, _text(f"{spot['number']}. {spot['class_name']}")[:40], align="C")
        pdf.set_xy(pdf.l_margin, top + tall + 8)


def build(*, mission_id: str, field_name: str, crop: str, flown_at: datetime | None, cover: Coverage | None,
          spots: list[dict[str, Any]], detection: str, thumb_dir: Path) -> bytes:
    pdf = _Report()
    pdf.set_title(_text(f"Crop survey {field_name or mission_id}"))
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(*FIELD_LINE)
    pdf.cell(0, 10, "Crop survey report", new_x="LMARGIN", new_y="NEXT")
    details = [field_name, crop, f"{flown_at:%d %B %Y, %H:%M}" if flown_at else "", f"Survey: {mission_id}"]
    pdf.body("   |   ".join(d for d in details if d), 10, MUTED)

    headline, explanation = result_message(spots, detection)
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(*(COLOURS[0] if spots else FIELD_LINE if detection == "full" else COLOURS[1]))
    pdf.multi_cell(0, 8, headline, new_x="LMARGIN", new_y="NEXT")
    pdf.body(explanation)
    pdf.ln(2)
    if cover:
        if cover.field is not None:
            pdf.body(f"Field size: {acres(cover.field.area):.2f} acres ({cover.field.area / 10_000:.2f} hectares)")
        share = f", about {cover.percent:.0f}% of the field" if cover.percent is not None else ""
        pdf.body(f"Area photographed: about {acres(cover.scanned_m2):.2f} acres{share}")
    else:
        pdf.body("Area photographed: not known, because no survey photos have a GPS position.")

    pdf.heading("Before you act")
    pdf.body("This report was made automatically from drone photos and can be wrong. Check the marked spots yourself and "
             "ask an agriculture expert before spraying or treating the crop. The photographed area is an estimate.")

    colours = {name: COLOURS[i % len(COLOURS)] for i, name in enumerate(dict.fromkeys(s["class_name"] for s in spots))}
    if cover:
        _map(pdf, cover, spots, colours)
    if spots:
        _spots(pdf, spots, colours, thumb_dir)
    return bytes(pdf.output())
