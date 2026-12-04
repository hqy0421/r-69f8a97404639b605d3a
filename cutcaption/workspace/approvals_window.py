"""Proofreader window for confirming translations against their linked source captions."""

from pathlib import Path
from tkinter import filedialog, ttk

from ..quality.approvals import (
    APPROVED, BOTH_CHANGED, REVIEW_STATES, TRANSLATION_CHANGED, confirm_approval,
    linked_source, read_approvals, review_directory, review_snapshot, save_approvals, source_language,
)
from ..release.tables import text_csv
from .reporting import Report, Table, describe, entry, note, select, subsection

STATE_FILTERS = ["Needs review", "All", APPROVED, *REVIEW_STATES]


def workspace_approvals(work):
    path = filedialog.asksaveasfilename(
        parent=work.root, title="Choose a translation review file",
        initialfile=f"{work.project.version}.approvals.json",
        defaultextension=".json", filetypes=(("Translation reviews", "*.json"), ("All files", "*.*")),
    )
    if path:
        return TranslationReview(work, Path(path))


class TranslationReview(Report):
    def __init__(self, work, target):
        self.work = work
        self.project = work.project
        self.path = target
        self.entries = read_approvals(target)
        # Token of the exact project revision this window was opened against. Every
        # confirmation must still match it, otherwise the window is showing stale captions.
        self.snapshot = review_snapshot(self.project)
        super().__init__(work.root, "Translation review", "1080x720")
        row = subsection(self.filters)
        self.scope = select(row, "Show", STATE_FILTERS, self.refresh, 13)
        languages = [track.language for track in work.project.tracks if track.language != source_language(work.project)]
        self.language = select(row, "Language", ["All tracks", *languages], self.refresh, 11)
        self.query = entry(row, "Search", width=22)
        ttk.Button(row, text="Filter", command=self.refresh).pack(side="left")
        row = subsection(self.filters)
        self.reviewer = entry(row, "Reviewer", width=24)
        ttk.Button(row, text="Confirm selected translation", command=self.confirm).pack(side="left")
        ttk.Button(row, text="Reload window", command=self.reload).pack(side="left", padx=(8, 0))
        self.table = Table(self.data, [
            ("Translation", 105), ("Language", 76), ("Review state", 135),
            ("Linked source", 105), ("Source caption now", 250), ("Confirmed", 150), ("Reviewer", 110),
        ], select=self.detail, activate=self.focus_source)
        self.text = note(self.data, 7)
        self.button("Save review CSV…", self.export)
        self.source_button = self.button("Locate current source sentence", self.focus_source)
        self.cue_button = self.button("Locate translation", self.focus_translation)
        self.refresh()

    def chosen_language(self):
        value = self.language.get()
        return None if value == "All tracks" else value

    @staticmethod
    def values(row):
        approval = row.approval
        return (
            row.cue_id, row.cue.language if row.cue else "", row.state,
            row.source.id if row.source else (approval.source_cue if approval else ""),
            " ".join(row.source.text.splitlines()) if row.source else "— unavailable —",
            f"{approval.confirmed} · {approval.cut}" if approval else "",
            approval.reviewer if approval else "",
        )

    def refresh(self):
        # The table always describes the workbench's live project; only confirmation
        # is gated on the snapshot captured when this window opened.
        self.project = self.work.project
        scope = self.scope.get()
        state = None if scope in ("Needs review", "All") else scope
        language = self.chosen_language()
        rows = review_directory(self.project, self.entries, language, state, self.query.get())
        if scope == "Needs review":
            rows = tuple(row for row in rows if row.state in REVIEW_STATES)
        self.table.replace(rows, self.values)
        total = review_directory(self.project, self.entries, language)
        pending = sum(row.state in REVIEW_STATES for row in total)
        stale = self.snapshot != review_snapshot(self.work.project)
        notice = " · project changed: reopen or reload the window before confirming" if stale else ""
        self.summary.set(
            f"{self.project.version} · {len(rows)} shown · {pending} of {len(total)} need review{notice}")
        self.detail(None)

    def reload(self):
        self.project = self.work.project
        self.entries = read_approvals(self.path)
        self.snapshot = review_snapshot(self.project)
        self.status.set("Reloaded the current project and saved approvals")
        self.refresh()

    def detail(self, row):
        self.cue_button.configure(state="normal" if row and row.cue is not None else "disabled")
        self.source_button.configure(state="normal" if row and row.source is not None else "disabled")
        if not row:
            describe(self.text, "")
            return
        lines = [f"Review state: {row.state}"]
        if row.cue is not None:
            lines.append(f"Translation now ({row.cue.language}): {' '.join(row.cue.text.splitlines())}")
        else:
            lines.append("Translation caption has been removed from the project.")
        if row.source is not None:
            lines.append(f"Source now ({row.source.language}): {' '.join(row.source.text.splitlines())}")
        else:
            lines.append("Linked source caption is no longer present.")
        approval = row.approval
        if approval is not None:
            lines.append("")
            lines.append(f"Last confirmed by {approval.reviewer} at {approval.confirmed} on cut {approval.cut}")
            lines.append(f"Source sentence seen then: {approval.source_text}")
            if row.source is not None and approval.source_text != row.source.text:
                lines.append("The source sentence has changed since that confirmation.")
            if row.cue is not None and row.state in (TRANSLATION_CHANGED, BOTH_CHANGED):
                lines.append("The translation caption itself has changed since it was confirmed.")
        else:
            lines.append("No confirmation on file yet.")
        describe(self.text, "\n".join(lines))

    def current_project(self):
        if self.project is not self.work.project:
            raise ValueError("The project changed. Reopen the translation review window to edit the latest cut.")
        if self.snapshot != review_snapshot(self.work.project):
            raise ValueError("The project changed while this window was open. "
                             "Reopen the translation review window to confirm against the current captions.")

    def confirm(self):
        row = self.table.selection()
        if row is None or row.cue is None:
            self.message("Select a translation caption to confirm.")
            return
        try:
            self.current_project()
            records = read_approvals(self.path)
            updated = confirm_approval(self.work.project, records, row.cue.id,
                                       self.reviewer.get(), self.snapshot)
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.message(error)
            return
        save_approvals(self.path, updated)
        self.entries = updated
        self.status.set(f"Confirmed {row.cue.id} against {row.source.id}")
        self.refresh()

    def focus_translation(self):
        self.focus(lambda row: row.cue.id if row.cue else None)

    def focus_source(self):
        self.focus(lambda row: row.source.id if row.source else None)

    def focus(self, target):
        row = self.table.selection()
        if row is None:
            return
        cue_id = target(row)
        if cue_id is None:
            self.message("The referenced caption is no longer present.")
            return
        if self.work.focus_cue(cue_id):
            self.status.set(f"Located {cue_id} at its current frame")

    def export(self):
        columns = ("translation", "language", "review_state", "linked_source", "source_now",
                   "confirmed", "cut", "reviewer", "source_when_confirmed", "translation_caption")
        rows = []
        for row in self.table.rows:
            approval = row.approval
            rows.append((
                row.cue_id, row.cue.language if row.cue else "", row.state,
                row.source.id if row.source else (approval.source_cue if approval else ""),
                row.source.text if row.source else "",
                approval.confirmed if approval else "", approval.cut if approval else "",
                approval.reviewer if approval else "", approval.source_text if approval else "",
                row.cue.text if row.cue else "",
            ))
        self.save("translation-review.csv", text_csv(columns, rows))
