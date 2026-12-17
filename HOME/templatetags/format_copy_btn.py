import re
from django import template

from HOME.templatetags.home_extras import _first_paragraph

register = template.Library()


@register.filter
def share_lead(value):
    """First paragraph of the story as plain text, for the Facebook, X and
    Instagram share text (it goes right after the headline). WhatsApp keeps
    using filter_copy_btn_text below, which stays empty on purpose.

    Takes the RAW story content (`blog.content`), not the rendered HTML, and
    reuses the same first-paragraph rules as the story cards: blank lines,
    image directives, bare URLs and markdown markers are skipped or stripped.
    """
    return _first_paragraph(value or "")


@register.filter
def filter_copy_btn_text(value):
    # Because i want the whatsapp share to not contain the first paragraph -  i am stoppin this from returning anythign for now
    return ""
    if not value:
        return ""

    # Walk lines, skip blanks and image directives, take the first real line
    needed = ""
    for line in value.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^img[lr]\s+", stripped):
            continue
        needed = stripped
        break

    if not needed:
        return ""

    # Strip leading heading markers: "# ", "## ", etc.
    needed = re.sub(r"^#+\s*", "", needed)

    # Strip bullet markers: "* ", "- "
    needed = re.sub(r"^[*\-]\s+", "", needed)

    # Strip numbered list markers: "1. ", "2) "
    needed = re.sub(r"^\d+[.)]\s+", "", needed)

    # Strip bold/italic: **x**, __x__, *x*, _x_, ***x***
    needed = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", needed)
    needed = re.sub(r"\*\*(.+?)\*\*", r"\1", needed)
    needed = re.sub(r"__(.+?)__", r"\1", needed)
    needed = re.sub(r"\*(.+?)\*", r"\1", needed)
    needed = re.sub(r"_(.+?)_", r"\1", needed)

    # Strip inline code and strikethrough
    needed = re.sub(r"`(.+?)`", r"\1", needed)
    needed = re.sub(r"~~(.+?)~~", r"\1", needed)

    # Strip links [label](url) -> label, and images ![alt](url) -> alt
    needed = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", needed)
    needed = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", needed)

    # Strip any leftover HTML tags
    needed = re.sub(r"<[^>]+>", "", needed)

    # Collapse extra whitespace
    needed = re.sub(r"[ \t]+", " ", needed)

    return "** JUST IN **\n\n" + needed.strip()
