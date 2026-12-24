"""Archive club after dark — terminal palette and component styles."""

BG, PANEL, RAISED = "#1c192b", "#262239", "#37304e"
INK, MUTED, EDGE = "#fff4ed", "#bcb3d3", "#615476"
PINK, MINT, LAV, PEACH, SKY = "#ffacce", "#97e5ce", "#c9b4ff", "#ffcb99", "#a9d9ff"
RATING_COLORS = dict(enumerate((
    MUTED, "#ff8b99", "#ff9e91", "#ffb68a", PEACH, "#ffe09b",
    "#e1e9a6", "#ace6ae", MINT, SKY, PINK,
)))


def style_table(table):
    # Keep the pink selection dot and rating colours visible on the cursor row.
    table.cursor_foreground_priority = "renderable"


CSS = f"""
Screen {{ background: {BG}; color: {INK}; }}
* {{ scrollbar-color: {EDGE}; scrollbar-background: {BG}; scrollbar-color-hover: {LAV};
    scrollbar-color-active: {PINK}; }}
Header, Footer {{ background: {RAISED}; color: {PINK}; }}
HeaderClock {{ background: {PANEL}; color: {MINT}; }}
FooterKey .footer-key--key {{ color: {PINK}; background: {PANEL}; }}
FooterKey .footer-key--description {{ color: {INK}; }}
Tabs, Tab {{ background: {PANEL}; color: {MUTED}; }}
Tab:hover {{ background: {RAISED}; color: {INK}; }}
Tab.-active {{ background: {RAISED}; color: {PINK}; text-style: bold; }}
Tabs Underline {{ background: {BG}; }}
Tabs Underline > .underline--bar {{ color: {PINK}; background: {EDGE}; }}
DataTable {{ height: 1fr; background: {BG}; color: {INK}; }}
DataTable > .datatable--header {{ background: {RAISED}; color: {LAV}; text-style: bold; }}
DataTable > .datatable--even-row {{ background: {PANEL}; }}
DataTable > .datatable--hover {{ background: {RAISED}; }}
DataTable > .datatable--cursor {{ background: #463956; color: {INK}; }}
DataTable:focus > .datatable--cursor {{ background: #533557; color: #fff6dc; text-style: bold; }}
Input, SelectCurrent {{ background: {PANEL}; border: tall {EDGE}; color: {INK}; }}
Input:focus, Select:focus SelectCurrent {{ border: tall {PINK}; background: {RAISED}; }}
Input > .input--placeholder {{ color: {MUTED}; }}
OptionList {{ background: {PANEL}; color: {INK}; }}
OptionList:focus > .option-list--option-highlighted {{ background: #653c5c; color: {INK}; }}
Bar > .bar--bar {{ color: {MINT}; }}
Bar > .bar--complete {{ color: {PINK}; }}
#detail {{ width: 46%; border-left: tall {LAV}; padding: 0 1; }}
.cover {{ width: 24; height: 16; margin: 0 1 1 0; }}
.mascot-cover {{ width: 29; height: 11; }}
EmptyState {{ height: 1; color: {MUTED}; padding: 0 1; background: {PANEL}; }}
.no-rows #detail {{ display: none; }}
#rate-banner, #rc-rate-banner {{ height: 1; padding: 0 1; background: {RAISED}; }}
#side {{ width: 46%; border-left: tall {LAV}; padding: 0 1; }}
#org-progress-row {{ height: 1; display: none; }}
#org-progress {{ width: 42; }}
#org-progress-text {{ width: 1fr; }}
#detail:focus, #side:focus {{ border-left: tall {PINK}; background: {PANEL}; }}
.bar {{ height: auto; padding: 0 1; }}
.bar Input {{ width: 1fr; }}
.bar Select {{ width: 24; }}
#manga-setup {{ height: auto; padding: 1 2; margin: 0 1; background: {PANEL}; border-left: thick {PEACH}; }}
#rc-mode {{ width: 40; }}
#rc-count {{ width: 16; }}
#rc-obs {{ width: 21; }}
#rc-hint {{ height: 1; padding: 0 1; }}
#rc-top {{ height: auto; }}
#rc-top .cover {{ margin: 0 2 1 0; }}
#rc-facts {{ width: 1fr; height: auto; padding: 1 0 0 0; }}
.tight #rc-count, .tight #rc-obs {{ display: none; }}
.stacked #rc-top {{ layout: vertical; }}
.title {{ color: {PINK}; text-style: bold; }}
.muted {{ color: {MUTED}; }}
ModalScreen {{ align: center middle; background: {BG} 75%; }}
.modal {{ width: 80; height: auto; max-height: 90%; border: round {PINK}; background: {PANEL}; padding: 1 2; }}
Button {{ margin: 0 1; }}
Button.-default {{ background: {RAISED}; color: {INK}; }}
Button.-primary {{ background: {PINK}; color: {BG}; }}
Button:focus {{ text-style: bold underline; }}
Button:hover {{ tint: {LAV} 12%; }}

Dashboard {{ padding: 0 1; }}
#desk {{ height: auto; background: {PANEL}; padding: 0 1; align-vertical: middle; }}
Megawan {{ width: 29; height: 11; margin-right: 2; }}
Megawan .cover {{ width: 22; height: 100%; margin: 0; }}
Megawan.emote {{ width: 9; height: 1; }}
#summary {{ height: auto; width: 1fr; }}
#speech {{ border: round {EDGE}; color: {INK}; background: {RAISED}; }}
#stickers {{ height: 3; }}
.sticker {{ width: 1fr; border: round {EDGE}; text-align: center; border-title-align: center; }}
#stats {{ height: auto; padding: 0 1; }}
#roots, #last-scan, #quick {{ padding: 0 1; }}
#watch {{ border: round {LAV}; border-title-color: {PINK}; border-title-style: bold;
    border-subtitle-color: {MUTED}; padding: 0 1; }}
#log {{ height: 1fr; min-height: 4; border: round {EDGE}; border-title-color: {SKY};
    background: {PANEL}; color: {INK}; padding: 0 1; }}
Dashboard.narrow #stickers {{ layout: grid; grid-size: 2 2; height: 6; }}
Dashboard.compact #desk {{ layout: vertical; align-horizontal: center; }}
Dashboard.compact #summary {{ width: 100%; }}
"""
