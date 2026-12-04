import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock


class DesktopTests(TestCase):
    def setUp(self):
        if importlib.util.find_spec("tkinter") is None:
            self.skipTest("Tkinter not installed")
        try:
            import tkinter as tk
        except ImportError as error:
            self.skipTest(f"Tkinter unavailable: {error}")
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.withdraw()
        self.root = root

    def test_desktop_edit_check_conform_and_export_controls(self):
        import tkinter as tk
        from tkinter import ttk

        from cutcaption.cues import load_project
        from cutcaption.desktop import EXAMPLES, Workbench

        def button(container, name):
            children = list(container.winfo_children())
            while children:
                child = children.pop()
                if isinstance(child, ttk.Button) and child.cget("text") == name:
                    return child
                children.extend(child.winfo_children())
            self.fail(f"no button {name}")

        workbench = Workbench(self.root, load_project(EXAMPLES / "pilot.json"))
        self.root.update()
        workbench.rows.selection_set("en-street")
        self.root.update()
        workbench.text_field.delete("1.0", "end")
        workbench.text_field.insert("1.0", "Follow the amber lights.")
        button(self.root, "Apply caption").invoke()
        self.root.update()
        self.assertEqual(workbench.project.visible("en", 11)[0].text, "Follow the amber lights.")
        bridge = next(key for key, row in workbench.finding_rows.items() if row.rule == "shot-crossing")
        workbench.findings.selection_set(bridge)
        self.root.update()
        self.assertEqual(workbench.frame, 6)

        with mock.patch("cutcaption.desktop.filedialog.askopenfilename",
                        return_value=str(EXAMPLES / "revision-b.json")):
            button(self.root, "Load cut decision").invoke()
        self.assertEqual(workbench.project.version, "cut-a")
        popup = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
        button(popup, "Accept conform").invoke()
        self.root.update()
        self.assertEqual(workbench.project.version, "cut-b")
        self.assertEqual(workbench.project.visible("en", 1)[0].text, "Follow the amber lights.")
        self.assertEqual(workbench.project.visible("en", 7), [])

        with TemporaryDirectory() as directory:
            with mock.patch("cutcaption.desktop.filedialog.askdirectory", return_value=directory), \
                    mock.patch("cutcaption.desktop.simpledialog.askstring", return_value="release"):
                button(self.root, "Export all tracks").invoke()
            self.assertEqual({path.name for path in (Path(directory) / "release").iterdir()},
                             {"en.vtt", "zh.vtt", "review.json"})


    def test_review_menu_catalog_markers_notes_import_and_snapshot_comparison(self):
        import tkinter as tk

        from cutcaption.desktop import EXAMPLES, Workbench
        from cutcaption.model.project import load_project

        work = Workbench(self.root, load_project(EXAMPLES / "pilot.json"))
        self.root.update()
        menu = self.root.nametowidget(self.root["menu"])
        review = self.root.nametowidget(menu.entrycget("Review", "menu"))

        def open_window(label):
            before = set(self.root.winfo_children())
            review.invoke(label)
            self.root.update()
            return next(child for child in self.root.winfo_children()
                        if child not in before and isinstance(child, tk.Toplevel))

        for title in ("Find captions…", "Timeline source register…", "Review track coverage…",
                      "Compare languages…", "Speaker workload…", "Edit timeline markers…",
                      "Project settings…"):
            open_window(title).destroy()

        with TemporaryDirectory() as directory:
            target = Path(directory)
            notes = target / "review.json"
            with mock.patch("cutcaption.workspace.notes_window.filedialog.asksaveasfilename",
                            return_value=str(notes)):
                open_window("Caption review notes…").destroy()
            with mock.patch("cutcaption.workspace.comparison_window.filedialog.askopenfilename",
                            return_value=str(EXAMPLES / "pilot.json")):
                open_window("Compare project snapshots…").destroy()
            with mock.patch("cutcaption.workspace.release_reports.filedialog.askopenfilename",
                            return_value=str(EXAMPLES / "revision-b.json")):
                open_window("Preview conform impact…").destroy()
            source = target / "translation.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:00,100\nFirst draft.\n", encoding="utf-8")
            with mock.patch("cutcaption.workspace.subrip_window.filedialog.askopenfilename", return_value=str(source)):
                dialog = open_window("Import SubRip subtitles…")
            toolbar = next(frame for frame in dialog.winfo_children()
                           if any(getattr(child, "cget", None) and child.winfo_class() == "TButton"
                                  and child.cget("text") == "Import ready subtitles"
                                  for child in frame.winfo_children()))
            next(child for child in toolbar.winfo_children()
                 if child.winfo_class() == "TButton" and child.cget("text") == "Import ready subtitles").invoke()
            self.root.update()
            self.assertIn("First draft.", [cue.text for cue in work.project.cues])

    def test_translation_review_anchors_source_and_rejects_stale_window(self):
        from dataclasses import replace
        from tkinter import ttk

        from cutcaption.desktop import EXAMPLES, Workbench
        from cutcaption.model.project import load_project
        from cutcaption.quality.approvals import (
            APPROVED, SOURCE_CHANGED, read_approvals, review_directory,
        )
        from cutcaption.workspace.approvals_window import TranslationReview

        def button(container, name):
            holder = getattr(container, "window", container)
            children = list(holder.winfo_children())
            while children:
                child = children.pop()
                if isinstance(child, ttk.Button) and child.cget("text") == name:
                    return child
                children.extend(child.winfo_children())
            self.fail(f"no button {name}")

        work = Workbench(self.root, load_project(EXAMPLES / "pilot.json"))
        self.root.update()
        menu = self.root.nametowidget(self.root["menu"])
        review_menu = self.root.nametowidget(menu.entrycget("Review", "menu"))
        labels = {review_menu.entrycget(index, "label") for index in range(review_menu.index("end") + 1)}
        self.assertIn("Translation review approvals…", labels)

        with TemporaryDirectory() as directory:
            approval_file = Path(directory) / "cut-a.approvals.json"
            room = TranslationReview(work, approval_file)
            self.root.update()
            tree = self.find_review_tree(room)

            def select(cue_id):
                iid = next(i for i in tree.get_children() if tree.item(i, "values")[0] == cue_id)
                tree.selection_set(iid)
                tree.event_generate("<<TreeviewSelect>>")
                self.root.update()

            select("zh-street")
            room.reviewer.set("Proofreader A")
            button(room, "Confirm selected translation").invoke()
            self.root.update()

            records = read_approvals(approval_file)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].source_text, "Follow the blue lights.")
            states = {row.cue_id: row.state for row in
                      review_directory(work.project, records, language="zh")}
            self.assertEqual(states["zh-street"], APPROVED)

            # Selecting a pending row locates the current source sentence in the workbench.
            select("zh-booth")
            button(room, "Locate current source sentence").invoke()
            self.root.update()
            en_booth = next(cue for cue in work.project.cues if cue.id == "en-booth")
            self.assertEqual(work.language.get(), "en")
            self.assertEqual(work.selected.id, "en-booth")
            self.assertEqual(work.frame, en_booth.start)

            # The source caption is edited twice while the review window stays open.
            en_street = next(cue for cue in work.project.cues if cue.id == "en-street")
            first = work.project.edit_cue("en-street", replace(en_street, text="First revision."))
            work.refresh(first)
            second = first.edit_cue("en-street", replace(en_street, text="Second revision."))
            work.refresh(second)
            room.refresh()
            self.root.update()

            # The live queue flags only the linked translation for re-review; the stale
            # window cannot turn it approved again and must not write anything.
            states = {row.cue_id: row.state for row in
                      review_directory(work.project, records, language="zh")}
            self.assertEqual(states["zh-street"], SOURCE_CHANGED)
            self.assertNotEqual(states["zh-booth"], SOURCE_CHANGED)
            # Approved rows leave the default "Needs review" filter; show all rows.
            room.scope.set("All")
            room.refresh()
            self.root.update()
            select("zh-street")
            button(room, "Confirm selected translation").invoke()
            self.root.update()
            self.assertEqual(read_approvals(approval_file), records)
            self.assertIn("changed", room.status.get())

            # Reloading pins the window to the current project; confirmation now succeeds.
            button(room, "Reload window").invoke()
            self.root.update()
            tree = self.find_review_tree(room)
            select("zh-street")
            button(room, "Confirm selected translation").invoke()
            self.root.update()
            reconfirmed = read_approvals(approval_file)
            self.assertEqual(len(reconfirmed), 1)
            self.assertEqual(reconfirmed[0].source_text, "Second revision.")
            states = {row.cue_id: row.state for row in
                      review_directory(work.project, reconfirmed, language="zh")}
            self.assertEqual(states["zh-street"], APPROVED)
            room.window.destroy()

    def find_review_tree(self, room):
        from tkinter import ttk
        stack = list(room.window.winfo_children())
        while stack:
            widget = stack.pop()
            if isinstance(widget, ttk.Treeview):
                return widget
            stack.extend(widget.winfo_children())
        self.fail("review tree not found")
