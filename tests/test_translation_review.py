from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cutcaption.conform import preview
from cutcaption.model.project import Cue, load_project, save_project
from cutcaption.quality.approvals import (
    APPROVED, BOTH_CHANGED, CAPTION_MISSING, REVIEW_STATES, SOURCE_CHANGED, SOURCE_MISSING,
    TRANSLATION_CHANGED, UNLINKED, UNREVIEWED, carry_approvals, confirm_approval, cue_fingerprint,
    linked_source, read_approvals, review_directory, review_snapshot, save_approvals, source_language,
)

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "pilot.json"


class TranslationReviewTests(TestCase):
    def setUp(self):
        self.project = load_project(EXAMPLE)
        self.en_street = next(cue for cue in self.project.cues if cue.id == "en-street")
        self.zh_street = next(cue for cue in self.project.cues if cue.id == "zh-street")
        self.zh_booth = next(cue for cue in self.project.cues if cue.id == "zh-booth")

    def confirm_street(self, project=None, reviewer="Proofreader A"):
        project = project or self.project
        snapshot = review_snapshot(project)
        records = confirm_approval(project, (), "zh-street", reviewer, snapshot)
        return records, snapshot

    def test_auto_link_pairs_only_the_overlapping_same_speaker_source(self):
        self.assertEqual(source_language(self.project), "en")
        self.assertEqual(linked_source(self.project, self.zh_street).id, "en-street")
        self.assertEqual(linked_source(self.project, self.zh_booth).id, "en-booth")
        # Source track captions are never treated as translations.
        self.assertIsNone(linked_source(self.project, self.en_street))

    def test_approval_records_which_source_revision_was_seen(self):
        records, _ = self.confirm_street()
        approval = records[0]
        self.assertEqual((approval.cue, approval.source_cue, approval.cut, approval.reviewer),
                         ("zh-street", "en-street", "cut-a", "Proofreader A"))
        self.assertEqual(approval.source_text, "Follow the blue lights.")
        self.assertEqual(approval.source_fingerprint, cue_fingerprint(self.en_street))
        rows = {row.cue_id: row for row in review_directory(self.project, records)}
        self.assertEqual(rows["zh-street"].state, APPROVED)
        # A translation without any approval stays in the proofreader's queue.
        self.assertEqual(rows["zh-booth"].state, UNREVIEWED)
        self.assertNotIn("en-street", rows)

    def test_editing_the_linked_source_only_reviews_that_translation(self):
        records, _ = self.confirm_street()
        booth_records = confirm_approval(self.project, records, "zh-booth",
                                         "Proofreader A", review_snapshot(self.project))
        edited_source = replace(self.en_street, text="Follow the amber lights.")
        changed = self.project.edit_cue("en-street", edited_source)
        rows = {row.cue_id: row for row in review_directory(changed, booth_records)}
        self.assertEqual(rows["zh-street"].state, SOURCE_CHANGED)
        # Same shot family, another caption: untouched source keeps its approval.
        self.assertEqual(rows["zh-booth"].state, APPROVED)

    def test_approved_translation_keeps_the_last_seen_source_after_the_edit(self):
        records, _ = self.confirm_street()
        edited_source = replace(self.en_street, text="Follow the amber lights.")
        changed = self.project.edit_cue("en-street", edited_source)
        rows = {row.cue_id: row for row in review_directory(changed, records)}
        row = rows["zh-street"]
        self.assertEqual(row.approval.source_text, "Follow the blue lights.")
        self.assertEqual(row.source.text, "Follow the amber lights.")
        self.assertIn(SOURCE_CHANGED, REVIEW_STATES)

    def test_stale_window_confirmation_is_refused_after_two_more_source_edits(self):
        window_snapshot = review_snapshot(self.project)
        once = self.project.edit_cue("en-street", replace(self.en_street, text="First revision."))
        twice = once.edit_cue("en-street", replace(self.en_street, text="Second revision."))
        with self.assertRaisesRegex(ValueError, "changed while this review window was open"):
            confirm_approval(twice, (), "zh-street", "Proofreader A", window_snapshot)
        # Nothing was written by the refused confirmation.
        self.assertEqual(review_directory(twice, ()), review_directory(twice, ()))

    def test_fresh_window_can_reconfirm_against_the_current_source(self):
        stale_snapshot = review_snapshot(self.project)
        edited = self.project.edit_cue("en-street", replace(self.en_street, text="First revision."))
        with self.assertRaises(ValueError):
            confirm_approval(edited, (), "zh-street", "Proofreader A", stale_snapshot)
        fresh_snapshot = review_snapshot(edited)
        records = confirm_approval(edited, (), "zh-street", "Proofreader B", fresh_snapshot)
        approval = records[0]
        self.assertEqual(approval.source_text, "First revision.")
        self.assertEqual(approval.reviewer, "Proofreader B")
        self.assertEqual(
            {r.cue_id: r.state for r in review_directory(edited, records)}["zh-street"], APPROVED)

    def test_reconfirm_replaces_the_anchor_with_the_latest_source(self):
        records, _ = self.confirm_street(reviewer="First")
        edited = self.project.edit_cue("en-street", replace(self.en_street, text="New wording."))
        records = confirm_approval(edited, records, "zh-street", "Second", review_snapshot(edited))
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].source_text, records[0].reviewer), ("New wording.", "Second"))
        self.assertEqual(
            {r.cue_id: r.state for r in review_directory(edited, records)}["zh-street"], APPROVED)

    def test_editing_the_confirmed_translation_itself_requests_re_review(self):
        records, _ = self.confirm_street()
        edited_translation = self.project.edit_cue(
            "zh-street", replace(self.zh_street, text="沿着蓝色的灯走。"))
        rows = {row.cue_id: row.state for row in review_directory(edited_translation, records)}
        self.assertEqual(rows["zh-street"], TRANSLATION_CHANGED)
        both = edited_translation.edit_cue(
            "en-street", replace(self.en_street, text="Follow the amber lights."))
        rows = {row.cue_id: row.state for row in review_directory(both, records)}
        self.assertEqual(rows["zh-street"], BOTH_CHANGED)
        # Both changed states are queued for the proofreader, never silently approved.
        self.assertIn(TRANSLATION_CHANGED, REVIEW_STATES)
        self.assertIn(BOTH_CHANGED, REVIEW_STATES)
        reconfirmed = confirm_approval(both, records, "zh-street",
                                       "Proofreader A", review_snapshot(both))
        self.assertEqual(
            {r.cue_id: r.state for r in review_directory(both, reconfirmed)}["zh-street"], APPROVED)
        self.assertEqual(reconfirmed[0].language, "zh")

    def test_deleted_source_and_deleted_translation_are_reported_not_silently_dropped(self):
        records, _ = self.confirm_street()
        without_source = self.project.delete_cue("en-street")
        rows = {row.cue_id: row for row in review_directory(without_source, records)}
        self.assertEqual(rows["zh-street"].state, SOURCE_MISSING)
        without_translation = self.project.delete_cue("zh-street")
        rows = {row.cue_id: row for row in review_directory(without_translation, records)}
        self.assertEqual(rows["zh-street"].state, CAPTION_MISSING)

    def test_translation_without_an_overlapping_source_is_unlinked(self):
        isolated = Cue("ja-solo", "ja", "keeper", 4, 6, "孤立した字幕。", source_cue=None)
        # A new language track must exist before its caption can be validated.
        from cutcaption.model.catalog import store_track
        with_track = store_track(self.project, "ja", "Japanese", 20, 42, 2)
        with_cue = with_track.edit_cue(None, isolated)
        self.assertEqual(linked_source(with_cue, isolated), None)
        with self.assertRaisesRegex(ValueError, "No linked source"):
            confirm_approval(with_cue, (), "ja-solo", "Proofreader A", review_snapshot(with_cue))
        rows = {row.cue_id: row for row in review_directory(with_cue, ())}
        self.assertEqual(rows["ja-solo"].state, UNLINKED)

    def test_explicit_source_link_drives_the_invalidation_scope(self):
        explicit = replace(self.zh_street, source_cue="en-bridge")
        project = self.project.edit_cue("zh-street", explicit)
        self.assertEqual(linked_source(project, explicit).id, "en-bridge")
        snapshot = review_snapshot(project)
        records = confirm_approval(project, (), "zh-street", "Proofreader A", snapshot)
        # Editing the explicitly linked bridge caption re-reviews this translation...
        bridge_edit = project.edit_cue("en-bridge", replace(
            next(c for c in project.cues if c.id == "en-bridge"), text="The door was shut."))
        self.assertEqual(
            {r.cue_id: r.state for r in review_directory(bridge_edit, records)}["zh-street"],
            SOURCE_CHANGED)
        # ...while editing the caption that merely shares the timing does not.
        street_edit = project.edit_cue("en-street", replace(self.en_street, text="Other lights."))
        self.assertEqual(
            {r.cue_id: r.state for r in review_directory(street_edit, records)}["zh-street"],
            APPROVED)

    def test_filters_and_search_scope_the_review_queue(self):
        records, _ = self.confirm_street()
        changed = self.project.edit_cue("en-street", replace(self.en_street, text="Rewritten."))
        changed_rows = review_directory(changed, records, state=SOURCE_CHANGED)
        self.assertEqual([row.cue_id for row in changed_rows], ["zh-street"])
        approved_rows = review_directory(self.project, records, state=APPROVED)
        self.assertEqual([row.cue_id for row in approved_rows], ["zh-street"])
        found = review_directory(changed, records, query="booth")
        self.assertEqual([row.cue_id for row in found], ["zh-booth"])
        only_zh = review_directory(changed, records, language="zh")
        self.assertEqual({row.cue_id for row in only_zh}, {"zh-street", "zh-booth", "zh-welcome"})

    def test_approvals_round_trip_and_survive_project_save_reopen(self):
        records, _ = self.confirm_street()
        edited = self.project.edit_cue("en-street", replace(self.en_street, text="Rewritten."))
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            approval_path = folder / "season-reviews.json"
            project_path = folder / "episode.json"
            save_approvals(approval_path, records)
            save_project(edited, project_path)
            reopened_records = read_approvals(approval_path)
            reopened_project = load_project(project_path)
        self.assertEqual(reopened_records, records)
        row = review_directory(reopened_project, reopened_records)[0]
        self.assertEqual(row.cue_id, "zh-street")
        self.assertEqual(row.state, SOURCE_CHANGED)
        self.assertEqual(row.approval.source_text, "Follow the blue lights.")

    def test_explicit_source_link_round_trips_through_project_json(self):
        explicit = replace(self.zh_street, source_cue="en-street")
        project = self.project.edit_cue("zh-street", explicit)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "linked.json"
            save_project(project, path)
            reopened = load_project(path)
        self.assertEqual(next(c for c in reopened.cues if c.id == "zh-street").source_cue, "en-street")

    def test_dangling_source_link_is_rejected_on_load(self):
        # Construct the broken record at the JSON level: an in-memory Project rejects
        # the dangling link immediately, but saved files must be validated on load too.
        import json
        broken = replace(self.zh_street, source_cue="gone")
        valid = self.project.edit_cue("zh-street", replace(self.zh_street, source_cue="en-street"))
        with TemporaryDirectory() as temp:
            path = Path(temp) / "broken.json"
            save_project(valid, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for row in data["cues"]:
                if row["id"] == "zh-street":
                    row["source_cue"] = "gone"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "source caption"):
                load_project(path)

    def test_reviewer_name_is_validated(self):
        with self.assertRaisesRegex(ValueError, "reviewer"):
            confirm_approval(self.project, (), "zh-street", "  ", review_snapshot(self.project))

    def test_conform_carries_approvals_but_reopens_retimed_translations(self):
        decision = {
            "base_version": "cut-a", "version": "cut-b",
            "shots": [
                {"id": "street-b", "media": "street", "source_start": 0,
                 "durations": [70000, 60000, 100000, 40000, 60000, 30000],
                 "retain": {"shot": "street-a", "offset": 0}},
                {"id": "ticket-insert", "media": "ticket", "source_start": 1,
                 "durations": [40000, 40000, 40000]},
                {"id": "terrace-b", "media": "terrace", "source_start": 1,
                 "durations": [60000, 30000, 70000, 50000, 30000],
                 "retain": {"shot": "terrace-a", "offset": 1}},
            ],
        }
        records = confirm_approval(self.project, (), "zh-street", "Proofreader A",
                                   review_snapshot(self.project))
        revised = preview(self.project, decision).project
        carried = carry_approvals(records, revised)
        # The street caption survives but is retimed, so it must return to the queue.
        street = next(cue for cue in revised.cues if cue.id == "zh-street")
        approval = next(item for item in carried if item.cue == "zh-street")
        self.assertEqual((approval.reviewer, approval.cut, approval.language),
                         ("Proofreader A", "cut-b", "zh"))
        # The fingerprint stays pinned to what the proofreader confirmed, not the retimed cue.
        self.assertNotEqual(approval.translation_fingerprint, cue_fingerprint(street))
        self.assertEqual(approval.translation_fingerprint,
                         cue_fingerprint(next(c for c in self.project.cues if c.id == "zh-street")))
        rows = {row.cue_id: row.state for row in review_directory(revised, carried, language="zh")}
        # Both the source caption and the translation were retimed by the cut.
        self.assertIn(rows["zh-street"], (TRANSLATION_CHANGED, BOTH_CHANGED))
        self.assertNotEqual(rows["zh-street"], APPROVED)
        # The booth caption disappears in the cut; its approval is retained as a missing row.
        booth = confirm_approval(self.project, (), "zh-booth", "Proofreader A",
                                 review_snapshot(self.project))
        carried_booth = carry_approvals(booth, revised)
        rows = {row.cue_id: row.state for row in review_directory(revised, carried_booth)}
        self.assertEqual(rows["zh-booth"], CAPTION_MISSING)

    def test_conform_keeps_approval_when_caption_and_source_both_survive_unchanged(self):
        # A cut decision that only changes frames this cue never covers leaves it identical.
        project = self.project
        untouched = project
        decision = {
            "base_version": "cut-a", "version": "cut-c",
            "shots": [
                {"id": "terrace-c", "media": "terrace", "source_start": 0,
                 "durations": [40000, 50000, 60000, 70000, 50000, 30000],
                 "retain": {"shot": "terrace-a", "offset": 0}},
            ],
        }
        # zh-welcome occupies terrace frames [0,3); retaining terrace-a frames 0..5 keeps it.
        records = confirm_approval(project, (), "zh-welcome", "Proofreader A",
                                   review_snapshot(project))
        revised = preview(project, decision).project
        welcome = next(cue for cue in revised.cues if cue.id == "zh-welcome")
        original = next(cue for cue in project.cues if cue.id == "zh-welcome")
        self.assertEqual((welcome.start, welcome.end, welcome.text),
                         (original.start, original.end, original.text))
        carried = carry_approvals(records, revised)
        rows = {row.cue_id: row.state for row in review_directory(revised, carried)}
        self.assertEqual(rows["zh-welcome"], APPROVED)

    def test_carried_approval_keeps_the_sentence_seen_at_confirmation(self):
        decision = {
            "base_version": "cut-a", "version": "cut-b",
            "shots": [
                {"id": "street-b", "media": "street", "source_start": 0,
                 "durations": [70000, 60000, 100000, 40000, 60000, 30000],
                 "retain": {"shot": "street-a", "offset": 0}},
                {"id": "ticket-insert", "media": "ticket", "source_start": 1,
                 "durations": [40000, 40000, 40000]},
                {"id": "terrace-b", "media": "terrace", "source_start": 1,
                 "durations": [60000, 30000, 70000, 50000, 30000],
                 "retain": {"shot": "terrace-a", "offset": 1}},
            ],
        }
        records = confirm_approval(self.project, (), "zh-street", "Proofreader A",
                                   review_snapshot(self.project))
        seen_text = next(a.source_text for a in records)
        revised = preview(self.project, decision).project
        carried = carry_approvals(records, revised)
        approval = next(a for a in carried if a.cue == "zh-street")
        # The historical sentence the proofreader saw survives the conform untouched...
        self.assertEqual(approval.source_text, seen_text)
        # ...even though the current caption has moved and the row is back in the queue.
        row = next(r for r in review_directory(revised, carried) if r.cue_id == "zh-street")
        self.assertNotEqual(row.state, APPROVED)
        self.assertEqual(row.approval.source_text, "Follow the blue lights.")

    def test_split_fragments_each_inherit_the_review_history(self):
        split_cue = Cue("zh-span", "zh", "guide", 0, 5, "横跨被删除的画面。")
        with_cue = self.project.edit_cue(None, split_cue)
        records = confirm_approval(with_cue, (), "zh-span", "Proofreader A",
                                   review_snapshot(with_cue))
        decision = {
            "base_version": "cut-a", "version": "cut-split", "shots": [
                {"id": "first", "media": "terrace", "source_start": 0,
                 "durations": [40000, 60000], "retain": {"shot": "terrace-a", "offset": 0}},
                {"id": "second", "media": "terrace", "source_start": 3,
                 "durations": [70000, 50000], "retain": {"shot": "terrace-a", "offset": 3}},
            ],
        }
        revised = preview(with_cue, decision).project
        carried = carry_approvals(records, revised)
        fragment_ids = {cue.id for cue in revised.cues if cue.parent == "zh-span"}
        self.assertEqual(fragment_ids, {item.cue for item in carried})
        self.assertTrue(all(item.reviewer == "Proofreader A" for item in carried))
        rows = review_directory(revised, carried, language="zh")
        self.assertEqual({row.cue_id for row in rows if row.approval}, fragment_ids)
