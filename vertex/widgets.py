"""
vertex/widgets.py

Two small form widgets used by the Vertex forms:

* ``StarRatingWidget``  - 1 to 5 stars you click, instead of typing a number.
* ``ScoreSliderWidget`` - a 0 to 100 progress-bar slider, instead of typing a number.

Both are plain HTML with the styles in ``vertex/_widgets.html``, so they work in a modal and on a page.
"""

from django import forms
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext as _t

STAR_WORDS = {1: "Poor", 2: "Fair", 3: "Good", 4: "Very good", 5: "Excellent"}


class StarRatingWidget(forms.Widget):
    """Five stars; the chosen number is submitted as an ordinary value (1 to 5)."""

    def __init__(self, attrs=None):
        super().__init__(attrs)
        self.stars = 5

    def use_required_attribute(self, initial):
        return False

    def value_from_datadict(self, data, files, name):
        return data.get(name)

    def render(self, name, value, attrs=None, renderer=None):
        attrs = self.build_attrs(self.attrs, attrs)
        base_id = attrs.get("id") or f"id_{name}"
        try:
            current = int(value)
        except (TypeError, ValueError):
            current = 0
        # reversed in the markup so the stars to the left of the hovered one light up with plain CSS
        rows = []
        for n in range(self.stars, 0, -1):
            word = _t(STAR_WORDS[n])
            rows.append((f"{base_id}_{n}", name, n, n == current, f"{n} - {word}"))
        inner = format_html_join(
            "",
            '<input type="radio" id="{}" name="{}" value="{}"{}><label for="{}" title="{}">&#9733;</label>',
            ((i, nm, n, _checked(c), i, t) for i, nm, n, c, t in rows),
        )
        return format_html('<div class="vx-stars" id="{}" role="radiogroup">{}</div>', base_id, inner)


def _checked(flag):
    return format_html(" checked") if flag else ""


class ScoreSliderWidget(forms.Widget):
    """A 0 to 100 progress-bar slider. Until it is touched it submits nothing, so "not scored yet" stays empty."""

    def __init__(self, attrs=None, minimum=0, maximum=100, step=5):
        super().__init__(attrs)
        self.minimum, self.maximum, self.step = minimum, maximum, step

    def use_required_attribute(self, initial):
        return False

    def value_from_datadict(self, data, files, name):
        return data.get(name)

    def render(self, name, value, attrs=None, renderer=None):
        attrs = self.build_attrs(self.attrs, attrs)
        base_id = attrs.get("id") or f"id_{name}"
        try:
            current = int(value)
        except (TypeError, ValueError):
            current = None
        touched = current is not None
        shown = current if touched else "-"
        percent = 0 if not touched else round((current - self.minimum) * 100 / (self.maximum - self.minimum))
        # the name is set on the first move, so an untouched slider is not sent as 50
        on_input = (
            "this.name=this.dataset.name;this.style.setProperty('--p',this.value+'%');"
            "this.parentNode.querySelector('output').textContent=this.value;"
            "this.parentNode.classList.add('is-set')"
        )
        return format_html(
            '<div class="vx-score{}"><input type="range" id="{}" min="{}" max="{}" step="{}" value="{}" '
            'data-name="{}"{} style="--p:{}%" oninput="{}" aria-label="{}"><output>{}</output></div>',
            " is-set" if touched else "", base_id, self.minimum, self.maximum, self.step,
            current if touched else (self.minimum + self.maximum) // 2,
            name, format_html(' name="{}"', name) if touched else "", percent, on_input, _t("Score"), shown,
        )
