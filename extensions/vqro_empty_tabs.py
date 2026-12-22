"""The tabs extension's one empty-group placeholder, shared by extension placement policy."""
from vqro_extension_names import extension_backing

EMPTY_VIEW = "tabs-empty"
EMPTY_PANEL = {"kind": "panel", "title": "No tabs", "items": [
    {"text": "No tabs yet."},
    {"text": "Open a new tab", "command": "tabs.open"}]}


def placeholder_tab():
    return {"title": "No tabs", "node": {"view": EMPTY_VIEW}}


def clear_empty_placeholder(ext, group, *, owner=None):
    """Only a sole, unmodified tabs-owned placeholder is not user content.

    Tabs passes its authenticated backing name; other extensions resolve that same owner
    through the existing extension-name projection. Never discard a lookalike, a modified
    panel, a foreign owner's view or any real tabs beside a placeholder.
    """
    if owner is None:
        snapshot = dict(getattr(ext, "snapshot_header", {}) or {}, entries=ext.entries)
        owner = extension_backing("tabs", snapshot)
    tabs = group.get("tabs", [])
    if (len(tabs) == 1 and tabs[0].get("node") == {"view": EMPTY_VIEW}
            and ext.value("view/" + EMPTY_VIEW) == dict(EMPTY_PANEL, owner=owner)):
        group["tabs"] = []
        return True
    return False
