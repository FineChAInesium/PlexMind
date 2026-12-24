"""The dashboard is one HTML file whose script finds its elements by id.

These checks catch what moving things between pages can break, without a
browser: an element the script looks for that is gone, a menu entry without a
page, a long list drawn whole again, a style missing from the built CSS.
"""
import re
import unittest
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "plexmind" / "app" / "static"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
MARKUP, SCRIPT = PAGE.split("<script>\n// ─── Config", 1)


def section(page):
    """The markup of one page: from its <section> to the next one."""
    start = MARKUP.index(f'<section id="page-{page}"')
    end = MARKUP.find("<section id=", start + 1)
    return MARKUP[start:end if end != -1 else len(MARKUP)]


class DashboardLayoutTests(unittest.TestCase):
    def test_every_id_the_script_looks_up_exists_once(self):
        ids = Counter(re.findall(r'\bid="([^"${}]+)"', PAGE))
        looked_up = set(re.findall(r"""getElementById\(\s*['"]([^'"]+)['"]\s*\)""", SCRIPT))
        self.assertGreater(len(looked_up), 100)
        self.assertEqual(sorted(i for i in looked_up if i not in ids), [])
        self.assertEqual(sorted(i for i, n in ids.items() if n > 1), [])

    def test_every_menu_entry_has_a_page_and_a_title(self):
        menu = re.findall(r'<button data-page="([a-z]+)" class="nav-item', MARKUP)
        titles = SCRIPT.split("const PAGE_TITLES = {", 1)[1].split("};", 1)[0]
        self.assertEqual(len(menu), len(set(menu)))
        self.assertEqual(set(menu), set(re.findall(r"(?m)^  ([a-z]+): '", titles)))
        for page in menu:
            self.assertIn(f'<section id="page-{page}"', MARKUP)

    def test_dashboard_page_is_health_tasks_and_numbers(self):
        dashboard = section("dashboard")
        self.assertIn('id="tasks-tbody"', dashboard)
        # Model choice is on Settings; the schedule editors are with their jobs.
        for moved in ('id="llm-model-select"', 'id="model-advisor-list"', 'id="sched-editor"', "data-sched="):
            self.assertNotIn(moved, dashboard)
        settings = section("settings")
        for wanted in ('id="llm-model-select"', 'id="trial-start"', 'id="model-advisor-list"'):
            self.assertIn(wanted, settings)
        # A model is rarely changed: no menu entry, and an old link still lands on it.
        self.assertNotIn('data-page="models"', MARKUP)
        self.assertIn("if (raw === 'models') return 'settings';", SCRIPT)
        self.assertIn('id="sched-editor"', section("recommendations"))
        # One request lists every job, for the table and the dots in the menu.
        self.assertIn("/api/scripts/jobs", SCRIPT)

    def test_every_task_row_has_a_page_and_a_job_the_server_knows(self):
        rows = SCRIPT.split("const TASKS = [", 1)[1].split("];", 1)[0]
        tasks = re.findall(r"\{ job: '([a-z-]+)', title: '[^']+', page: '([a-z]+)'", rows)
        self.assertEqual(len(tasks), 7)
        controller = (ROOT / "scripts" / "control_server.py").read_text(encoding="utf-8")
        for job, page in tasks:
            self.assertIn(f'<section id="page-{page}"', MARKUP)
            if job != "recommendations":  # runs in the API, not in the script controller
                self.assertIn(f'"{job}"', controller)

    def test_last_run_shows_what_an_earlier_failure_holds_back(self):
        # A held-back file no longer makes each run end "with errors"; the
        # count beside the run's result is what keeps it in view.
        last_run = SCRIPT.split("function lastRunHtml(state) {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("${heldBackHtml(state)}", last_run)
        held = SCRIPT.split("function heldBackHtml(state) {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("state.held_back", held)
        self.assertIn("held back</span>", held)
        controller = (ROOT / "scripts" / "control_server.py").read_text(encoding="utf-8")
        self.assertIn('"held_back": _held_back(job)', controller)
        for script, job in (("transcribe.sh", "transcribe"), ("translate.sh", "translate")):
            text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
            self.assertIn(f'write_held_back {job} "$HELD_BACK"', text)
            # Only a failure of the run itself ends it with errors.
            self.assertNotIn('if [ "$SKIPPED_FAILED" -gt 0 ] || [ "$FAILED_THIS_RUN" -gt 0 ]', text)

    def test_long_lists_show_a_page_at_a_time(self):
        for key in ("users", "sync", "retime"):
            self.assertIn(f"pageOf('{key}'", SCRIPT)
        self.assertNotIn(".slice(0, 50)", SCRIPT)

    def test_subtitle_sync_has_its_own_page(self):
        subtitles = section("subtitles")
        for wanted in ('id="sync-mode"', 'id="sync-problems"', 'id="retime-reported"', 'id="retime-results"'):
            self.assertIn(wanted, subtitles)
        maintenance = section("maintenance")
        self.assertNotIn('id="sync-problems"', maintenance)
        for job in ("maintenance-audit", "maintenance-dupes", "maintenance-pgs"):
            self.assertIn(f'data-sched="{job}"', maintenance)
            self.assertIn(f'data-sched-summary="{job}"', maintenance)
            self.assertIn(f'data-last-run="{job}"', maintenance)

    def test_cloud_ai_has_a_switch_for_every_job_the_server_routes(self):
        settings = section("settings")
        for wanted in ('id="cloud-form"', 'id="cloud-jobs"', 'id="cloud-api-url"', 'id="cloud-model"', 'id="cloud-test"'):
            self.assertIn(wanted, settings)
        # The key is typed into a password field and never put back into it.
        self.assertIn('id="cloud-api-key" type="password"', settings)
        self.assertIn("document.getElementById('cloud-api-key').value = '';", SCRIPT)
        self.assertNotIn("data.api_key", SCRIPT)
        rows = SCRIPT.split("const CLOUD_JOB_ROWS = [", 1)[1].split("];", 1)[0]
        route = (ROOT / "scripts" / "llm_route.py").read_text(encoding="utf-8")
        known = re.findall(r'"([a-z]+)": "(?:cloud|local)"', route.split("DEFAULT_JOBS = {", 1)[1].split("}", 1)[0])
        self.assertEqual(re.findall(r"\{ id: '([a-z]+)'", rows), known)
        # Each switch has exactly two sides, and says what leaves the server.
        self.assertEqual(SCRIPT.count("side(row, 'local', 'Local')"), 1)
        self.assertEqual(SCRIPT.count("side(row, 'cloud', 'Cloud')"), 1)
        self.assertEqual(rows.count("sends: 'On Cloud, "), len(known))
        for path in ("/api/llm/cloud`", "'/api/llm/cloud'", "'/api/llm/cloud/test'"):
            self.assertIn(path, SCRIPT)
        # The classes the switch is drawn with are in the built stylesheet.
        css = (STATIC / "css" / "styles.css").read_text(encoding="utf-8")
        for rule in (".inline-flex", ".bg-violet-600", r".hover\:bg-slate-800:hover", r".bg-slate-900\/70", r".py-1\.5", ".text-amber-300", ".text-emerald-300"):
            self.assertIn(rule, css)

    def test_agent_is_a_third_side_for_translation_only(self):
        settings = section("settings")
        # Hidden until an agent container answers, or translation is set to it.
        self.assertIn('<div id="agent-box" class="hidden ', settings)
        for wanted in ('id="agent-state"', 'id="agent-model"', 'id="agent-reserve" type="number" min="0" max="95"'):
            self.assertIn(wanted, settings)
        # The box says whose account is used and what goes to Google.
        self.assertIn("signed in with your Google account inside the agent container", settings)
        self.assertIn("go to Google", settings)
        rows = SCRIPT.split("const CLOUD_JOB_ROWS = [", 1)[1].split("];", 1)[0]
        self.assertEqual(re.findall(r"\{ id: '([a-z]+)', name: '[^']+', agent: true", rows), ["translation"])
        self.assertEqual(SCRIPT.count("side(row, 'agent', 'Agent')"), 1)
        self.assertIn("row.agent && agentShown() ? side(row, 'agent', 'Agent') : ''", SCRIPT)
        route = (ROOT / "scripts" / "llm_route.py").read_text(encoding="utf-8")
        self.assertIn('WHERE = {"recommendations": ("local", "cloud"), "translation": ("local", "cloud", "agent")}', route)
        # The page never asks for, shows or sends a Google sign-in.
        for field in ("agent_model", "agent_reserve_pct", "agent_redo"):
            self.assertIn(f"body.{field} = ", SCRIPT)
        box = settings.split('id="agent-box"', 1)[1].split('id="cloud-status"', 1)[0]
        self.assertNotIn('type="password"', box)
        self.assertEqual(re.findall(r'<(?:input|select) id="([a-z-]+)"', box), ["agent-model", "agent-reserve", "agent-redo"])
        # Redoing older translations is off until chosen, and says what happens to the old file.
        redo = box.split('<select id="agent-redo"', 1)[1].split("</select>", 1)[0]
        self.assertEqual(re.findall(r'<option value="([a-z_]+)"', redo), ["off", "next_up", "all"])
        self.assertIn("is kept in the data folder under quarantine/translation-redo", box)
        self.assertIn("Subtitles people made are left alone", box)
        self.assertIn('AGENT_REDO = ("off", "next_up", "all")', route)

    def test_cloud_and_agent_are_two_labelled_boxes_and_every_job_is_listed(self):
        settings = section("settings")
        card = settings.split('id="cloud-form"', 1)[1].split("</form>", 1)[0]
        # In the order of the switch: the job rows, the Cloud box, the Agent box.
        order = [card.index(mark) for mark in ('id="cloud-jobs"', 'id="cloud-box"', 'id="agent-box"', 'id="cloud-status"', 'id="cloud-save"')]
        self.assertEqual(order, sorted(order))
        # The provider's address, key, model and test belong to the Cloud box alone.
        cloud = card.split('id="cloud-box"', 1)[1].split('id="agent-box"', 1)[0]
        self.assertEqual(re.findall(r'<(?:input|select|button)[^>]* id="([a-z-]+)"', cloud),
                         ["cloud-api-url", "cloud-api-key", "cloud-key-remove", "cloud-model", "cloud-test", "cloud-fold"])
        # A service no job is set to shows its heading only; its settings open on request
        # and whenever a job is switched to it.
        for where in ("cloud", "agent"):
            self.assertIn(f'id="{where}-body"', card)
            self.assertIn(f'id="{where}-fold" data-fold="{where}"', card)
        self.assertIn("const open = names.length > 0 || serviceOpen[where];", SCRIPT)
        self.assertIn("fold.classList.toggle('hidden', names.length > 0);", SCRIPT)
        # The agent's state line stays in view when its settings are folded.
        self.assertLess(card.index('id="agent-state"'), card.index('id="agent-body"'))
        # Each box says in a line what it is, and which jobs are set to it.
        self.assertIn("· a provider's API, with your own key", cloud)
        agent = card.split('id="agent-box"', 1)[1].split('id="cloud-status"', 1)[0]
        self.assertIn("· Google Antigravity, on your own plan", agent)
        self.assertIn("No API key.", agent)
        self.assertIn("it cannot transcribe", agent)
        for tag in ('id="cloud-used"', 'id="agent-used"'):
            self.assertIn(tag, card)
        self.assertIn("for (const where of ['cloud', 'agent'])", SCRIPT)
        self.assertIn("'Not used by any job'", SCRIPT)
        # Transcription is listed with the reason it has no switch, and cannot be sent anywhere.
        fixed = SCRIPT.split("const FIXED_JOB_ROWS = [", 1)[1].split("];", 1)[0]
        self.assertEqual(re.findall(r"\{ name: '([^']+)'", fixed), ["Transcription"])
        self.assertIn("Always on this server.", fixed)
        self.assertNotIn("id:", fixed)
        self.assertIn(">Local only</span>", SCRIPT)
        route = (ROOT / "scripts" / "llm_route.py").read_text(encoding="utf-8")
        self.assertNotIn('"transcription"', route.split("WHERE = {", 1)[1].split("}", 1)[0])
        css = (STATIC / "css" / "styles.css").read_text(encoding="utf-8")
        for rule in (r".border-violet-500\/40", r".bg-emerald-500\/10", r".border-emerald-500\/30", r".bg-slate-800\/60",
                     r".border-slate-700\/60", ".cursor-default", ".rounded-full", r".px-2\.5", r".py-0\.5", r".text-\[10px\]", ".py-2"):
            self.assertIn(rule, css)

    def test_stylesheet_was_rebuilt_for_the_markup(self):
        # The image does not build the CSS: a class used in the page and missing
        # from styles.css shows unstyled. These came with the new layout.
        css = (STATIC / "css" / "styles.css").read_text(encoding="utf-8")
        for rule in (r".xl\:grid-cols-8", r".md\:table-cell", r".disabled\:opacity-40:disabled", r".max-w-\[30rem\]"):
            self.assertIn(rule, css)


if __name__ == "__main__":
    unittest.main()
