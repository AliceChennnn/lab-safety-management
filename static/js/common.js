"use strict";

const sidebarToggle = document.querySelector(".site-sidebar__toggle");
const sidebarNav = document.getElementById("site-sidebar-nav");

if (sidebarToggle && sidebarNav && sidebarNav.childElementCount > 0) {
    const narrowScreen = window.matchMedia("(max-width: 48rem)");

    function setSidebarExpanded(expanded) {
        sidebarToggle.setAttribute("aria-expanded", String(expanded));
        sidebarNav.hidden = !expanded;
    }

    function updateSidebarLayout() {
        const focusInNav = sidebarNav.contains(document.activeElement);
        const focusOnToggle = document.activeElement === sidebarToggle;

        sidebarToggle.hidden = !narrowScreen.matches;
        setSidebarExpanded(!narrowScreen.matches);

        if (narrowScreen.matches && focusInNav) {
            sidebarToggle.focus();
        } else if (!narrowScreen.matches && focusOnToggle) {
            sidebarNav.querySelector("summary, a[href]")?.focus();
        }
    }

    sidebarToggle.addEventListener("click", () => setSidebarExpanded(sidebarNav.hidden));
    sidebarNav.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && narrowScreen.matches && !event.defaultPrevented) {
            setSidebarExpanded(false);
            sidebarToggle.focus();
        }
    });
    narrowScreen.addEventListener("change", updateSidebarLayout);

    updateSidebarLayout();

    // Only remember disclosure preferences in this tab. The server builds every link.
    for (const group of sidebarNav.querySelectorAll(".nav-group")) {
        const key = "lab.nav." + group.dataset.group;
        try {
            const saved = sessionStorage.getItem(key);
            if (saved !== null && !group.querySelector('[aria-current="page"]')) {
                group.open = saved === "open";
            }
            group.addEventListener("toggle", () => {
                try {
                    sessionStorage.setItem(key, group.open ? "open" : "closed");
                } catch {
                    // Native details remain functional when storage is unavailable.
                }
            });
        } catch {
            // Storage can be blocked by browser privacy settings.
        }
    }
}
