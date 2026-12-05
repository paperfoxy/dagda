from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from dagda import themes
from journal.models import Profile

pytestmark = pytest.mark.django_db
STATIC = Path(settings.BASE_DIR) / "static"


def test_every_theme_has_its_stylesheet():
    slugs = [t.slug for t in themes.THEMES]
    assert len(slugs) == len(set(slugs))
    for theme in themes.THEMES:
        if theme.css:
            assert (STATIC / theme.css).is_file(), theme.slug
        assert theme.scheme in ("light", "dark", "light dark")
        assert theme.swatches


def test_cassette_is_the_default():
    assert themes.get(None).slug == "cassette"
    assert themes.get("no-such-theme").slug == "cassette"


def test_pages_load_the_default_theme(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert 'data-theme="cassette"' in page and "css/themes/cassette.css" in page


def test_choosing_a_theme_in_settings(logged_in, user, client):
    page = logged_in.get(reverse("settings")).content.decode()
    for theme in themes.THEMES:
        assert theme.name in page
    response = logged_in.post(reverse("settings"), {"theme": "terminal"})
    assert response.status_code == 302
    assert Profile.objects.get(user=user).theme == "terminal"
    assert response.cookies[themes.COOKIE].value == "terminal"
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "css/themes/terminal.css" in page and 'content="dark"' in page


def test_plain_loads_no_extra_stylesheet(logged_in):
    logged_in.post(reverse("settings"), {"theme": "plain"})
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "css/themes/" not in page and 'data-theme="plain"' in page


def test_unknown_theme_is_refused(logged_in, user):
    response = logged_in.post(reverse("settings"), {"theme": "comic-sans"})
    assert response.status_code == 200
    assert Profile.objects.filter(user=user, theme="comic-sans").count() == 0


def test_login_page_uses_the_remembered_theme(client):
    client.cookies[themes.COOKIE] = "frosted"
    assert "css/themes/frosted.css" in client.get(reverse("login")).content.decode()


def test_dagda_menu_lists_the_apps(logged_in):
    page = logged_in.get(reverse("meals:today")).content.decode()
    menu = page[page.index('class="dropdown appmenu"') : page.index("</details>")]
    for name in ("Dashboard", "Meals", "Exercise"):
        assert f">{name}</a>" in menu
    for name in ("History", "Settings"):
        assert f">{name}</a>" not in menu
    assert f'href="{reverse("meals:today")}" aria-current="page"' in menu
    day = logged_in.get(reverse("meals:day", args=["2026-12-01"])).content.decode()
    assert f'href="{reverse("meals:today")}" aria-current="page"' in day
    home = logged_in.get(reverse("dashboard")).content.decode()
    assert f'href="{reverse("dashboard")}" aria-current="page"' in home


def test_menu_button_has_history_settings_and_log_out(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    menu = page[page.index('class="dropdown acctmenu"') :]
    menu = menu[: menu.index("</details>")]
    assert ">History</a>" in menu and ">Settings</a>" in menu and "Log out" in menu
    assert f'action="{reverse("logout")}"' in menu


def test_bell_lists_open_questions(logged_in, enqueue):
    from journal.models import Clarification, Job

    entry = enqueue("pasta for tea")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, status=Job.Status.NEEDS_INPUT)
    q = Clarification.objects.create(job=job, question="How much pasta?", tool_call_id="c1")
    page = logged_in.get(reverse("history")).content.decode()
    start = page.index("bell-key")
    bell = page[start : page.index("</button>", start)]
    assert "has-alert" in bell and ">1</span>" in bell
    drawer = page[page.index('id="qpanel"') : page.index("</dialog>")]
    assert f'id="qc-{q.pk}"' in drawer and "How much pasta?" in drawer


def test_confirmations_go_to_the_alerts_tab_not_the_page(logged_in):
    response = logged_in.post(reverse("settings"), {"theme": "cassette"}, follow=True)
    page = response.content.decode()
    assert 'class="message success"' not in page
    alerts = page[page.index("qp-pane-alerts") : page.index("</dialog>")]
    assert "Settings saved." in alerts and "is-ping" in page
    assert logged_in.post(reverse("alerts_read")).status_code == 204
    again = logged_in.get(reverse("dashboard")).content.decode()
    assert 'data-alerts="0"' in again and "Settings saved." in again


def test_back_key_is_in_the_header(logged_in):
    page = logged_in.get(reverse("history")).content.decode()
    header = page[page.index('<header class="topbar">') : page.index("</header>")]
    assert 'class="back roundkey"' in header
    home = logged_in.get(reverse("dashboard")).content.decode()
    assert "back roundkey" not in home


def test_no_menu_when_logged_out(client):
    page = client.get(reverse("login")).content.decode()
    assert "appmenu" not in page and 'class="brand"' in page


def test_css_variables_are_not_defined_in_terms_of_themselves():
    import re

    for path in [STATIC / "css/dagda.css", *(STATIC / "css/themes").glob("*.css")]:
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", path.read_text()):
            assert f"var({name})" not in value, f"{path.name}: {name}"


def test_log_bar_is_one_line_with_a_pen_nib_send_button(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    bar = page[page.index('class="logbar"') : page.index("</form>", page.index('class="logbar"'))]
    assert 'rows="1"' in bar and "data-enter-sends" in bar and "data-grow" in bar
    assert "ph-pen-nib" in bar and 'aria-label="What happened?"' in bar
    assert "placeholder" not in bar and ">Log<" not in bar
    assert "<h1>What happened?</h1>" not in page


def test_icons_are_self_hosted(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "vendor/phosphor/regular/style.css" in page
    for weight, font in (("regular", "Phosphor.woff2"), ("fill", "Phosphor-Fill.woff2")):
        assert (STATIC / "vendor/phosphor" / weight / font).is_file()
        css = (STATIC / "vendor/phosphor" / weight / "style.css").read_text()
        assert "http" not in css.split("}")[0]  # the font loads from here, not a CDN


def test_every_tracker_has_an_icon(logged_in):
    from agent.registry import registry

    css = (STATIC / "vendor/phosphor/regular/style.css").read_text()
    for tracker in registry.all():
        assert f".ph-{tracker.icon}:before" in css, tracker.slug


def test_full_width_blocks_reach_both_edges_at_any_size():
    css = (STATIC / "css" / "dagda.css").read_text()
    # no cap that stops the log bar, divider or queue short on a wide screen
    assert "max-width: 1400px" not in css
    for block in (".logcard", ".qdivider", ".queue-wrap"):
        rule = css.split(block + " {", 1)[1].split("}", 1)[0]
        assert "width: var(--page-width)" in rule


def test_cassette_dots_cover_the_whole_window():
    css = (STATIC / "css" / "themes" / "cassette.css").read_text()
    html_rule = css.split("\nhtml {", 1)[1].split("}", 1)[0]
    assert "radial-gradient" in html_rule


def test_header_shows_the_dagda_wordmark(client, logged_in):
    for page in (client.get(reverse("login")), logged_in.get(reverse("dashboard"))):
        html = page.content.decode()
        brand = html[html.index('class="brand"') :]
        assert '<svg class="wordmark"' in brand[:300] and 'aria-label="Dagda"' in brand[:300]


def test_small_mark_and_icons_exist(logged_in):
    from django.template.loader import render_to_string

    assert 'aria-label="Dagda"' in render_to_string("brand/mark.svg")
    for name in ("dagda-mark.svg", "dagda-mark-192.png", "dagda-mark-512.png"):
        assert (STATIC / "brand" / name).is_file()
    assert "brand/dagda-mark.svg" in logged_in.get(reverse("dashboard")).content.decode()


def test_no_plain_hyperlinks_in_templates():
    """Every link is a button, a clickable card or row, or a menu item: none is left
    as a bare underlined hyperlink."""
    base = Path(settings.BASE_DIR)
    bare = []
    for path in (
        list(base.glob("templates/**/*.html"))
        + list(base.glob("*/templates/**/*.html"))
        + list(base.glob("trackers/*/templates/**/*.html"))
    ):
        for line in path.read_text().splitlines():
            for chunk in line.split("<a ")[1:]:
                tag = chunk.split(">", 1)[0]
                if "class=" not in tag and "menu" not in str(path):
                    bare.append(f"{path.relative_to(base)}: <a {tag}>")
    # the header menus' items are styled by .menu a
    bare = [b for b in bare if "item.url" not in b and "base.html" not in b]
    assert bare == []


@pytest.mark.parametrize("theme", [t.slug for t in themes.THEMES])
def test_links_are_never_underlined(theme):
    css = (STATIC / "css" / "dagda.css").read_text()
    assert "a { color: inherit; text-decoration: none; }" in css
    path = STATIC / "css" / "themes" / f"{theme}.css"
    if path.exists():
        assert "text-decoration: underline" not in path.read_text()


def test_settings_page_has_jump_keys_import_and_versions(logged_in):
    from django.urls import reverse

    page = logged_in.get(reverse("settings")).content.decode()
    for anchor in ('href="#st-you"', 'href="#st-targets"', 'href="#st-look"'):
        assert anchor in page
    assert reverse("exercise:strong_import") in page
    assert 'id="st-about"' in page
    assert "data-target-check" in page


def test_login_page_uses_lcd_inputs(client):
    page = client.get("/login/").content.decode()
    assert 'class="lcd fe-box lg-box"' in page
    assert 'name="next"' in page
