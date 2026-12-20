"""Present the verified outcome of the current POST without storing it in the browser."""

from django.shortcuts import render


def render_safety_result(request, *, title, facts, return_url, return_label, platform=False):
    """The caller supplies committed facts and a server-resolved, authorized read link."""
    return render(request, "components/operation_result.html", {
        "result_heading": title, "result_facts": facts, "result_url": return_url,
        "result_label": return_label, "platform": platform,
    })
