"""Translation review approvals anchored to the source caption observed by the reviewer.

An approval records the exact source caption revision present when a proofreader
confirmed a translation.  When the linked source caption is edited afterwards the
approval stays on file but its derived review state becomes "Source changed", so
only the associated translation is sent back for re-review.  A snapshot token taken
when a review view opens is required again at confirmation time, which stops a stale
window from marking a translation approved against captions that have since moved.
"""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from ..model.project import Cue, project_data

RECORD_FORMAT = "cutcaption-approvals/1"

APPROVED = "Approved"
UNREVIEWED = "Unreviewed"
SOURCE_CHANGED = "Source changed"
TRANSLATION_CHANGED = "Translation changed"
BOTH_CHANGED = "Source and translation changed"
SOURCE_MISSING = "Source missing"
CAPTION_MISSING = "Caption missing"
UNLINKED = "No source link"

# States that send an existing or pending translation back to the proofreader.
REVIEW_STATES = (
    SOURCE_CHANGED, TRANSLATION_CHANGED, BOTH_CHANGED,
    SOURCE_MISSING, CAPTION_MISSING, UNREVIEWED, UNLINKED,
)


@dataclass(frozen=True)
class Approval:
    id: str
    cut: str
    cue: str
    language: str
    source_cue: str
    source_text: str
    source_fingerprint: str
    translation_fingerprint: str
    reviewer: str
    confirmed: str


@dataclass(frozen=True)
class ReviewRow:
    approval: Approval | None
    cue: Cue | None
    source: Cue | None
    state: str

    @property
    def cue_id(self):
        if self.cue is not None:
            return self.cue.id
        return self.approval.cue if self.approval else ""


def cue_fingerprint(cue):
    data = json.dumps(asdict(cue), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def review_snapshot(project):
    """Token covering every caption in the current project; changes on any edit."""
    data = json.dumps(project_data(project), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_reviewer(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
        raise ValueError("Enter a reviewer name using at most 80 characters.")
    return value.strip()


def source_language(project):
    """The first language track is the source track the others are translated from."""
    return project.tracks[0].language


def linked_source(project, cue):
    """Resolve the source caption a translation is reviewed against.

    An explicit ``source_cue`` link wins.  Otherwise the source-language caption
    with the same speaker whose frame range overlaps most is paired automatically,
    so an edit to one source caption can only affect the translations paired to it.
    """
    by_id = {item.id: item for item in project.cues}
    if cue.source_cue is not None:
        source = by_id.get(cue.source_cue)
        if source is not None and source.language != cue.language:
            return source
        return None
    origin = source_language(project)
    if cue.language == origin:
        return None
    candidates = [
        other for other in project.cues
        if other.language == origin
        and other.speaker == cue.speaker
        and other.start < cue.end and cue.start < other.end
    ]
    if not candidates:
        return None
    # Greatest shared frame range wins; the caption id is a deterministic tie-break.
    return max(candidates, key=lambda other: (
        min(cue.end, other.end) - max(cue.start, other.start),
        other.id,
    ))


def _state_for(approval, source, cue):
    if approval is None:
        return UNLINKED if source is None else UNREVIEWED
    if cue is None:
        return CAPTION_MISSING
    if source is None:
        return SOURCE_MISSING
    source_moved = cue_fingerprint(source) != approval.source_fingerprint
    translation_moved = cue_fingerprint(cue) != approval.translation_fingerprint
    if source_moved and translation_moved:
        return BOTH_CHANGED
    if source_moved:
        return SOURCE_CHANGED
    if translation_moved:
        return TRANSLATION_CHANGED
    return APPROVED


def confirm_approval(project, records, cue_id, reviewer, snapshot):
    """Confirm one translation against the source caption it currently shows.

    The snapshot must match the project the review view opened with; otherwise the
    view is stale and the confirmation is refused before any state is written.
    """
    if snapshot != review_snapshot(project):
        raise ValueError("The project changed while this review window was open. "
                         "Reopen the review window and confirm against the current captions.")
    cue = next((item for item in project.cues if item.id == cue_id), None)
    if cue is None:
        raise ValueError("The selected translation no longer exists.")
    if cue.language == source_language(project):
        raise ValueError("Source track captions are not translations to confirm.")
    source = linked_source(project, cue)
    if source is None:
        raise ValueError("No linked source caption. Open the caption and align its timing or source link first.")
    name = validate_reviewer(reviewer)
    approval = Approval(
        uuid4().hex, project.version, cue.id, cue.language, source.id, source.text,
        cue_fingerprint(source), cue_fingerprint(cue), name, utc_now(),
    )
    # Re-confirmation replaces the previous anchor; the latest seen source is kept.
    return tuple(item for item in records if item.cue != cue.id) + (approval,)


def review_directory(project, records, language=None, state=None, query=""):
    """Build the proofreader's queue for every translation cue and orphaned approval."""
    by_id = {cue.id: cue for cue in project.cues}
    latest = {}
    for approval in records:
        latest[approval.cue] = approval
    origin = source_language(project)
    rows = []
    seen = set()
    for cue in project.cues:
        if cue.language == origin or (language is not None and cue.language != language):
            continue
        seen.add(cue.id)
        source = linked_source(project, cue)
        rows.append(ReviewRow(latest.get(cue.id), cue, source,
                              _state_for(latest.get(cue.id), source, cue)))
    for approval in records:
        if approval.cue in seen or (language is not None and approval.language != language):
            continue
        rows.append(ReviewRow(approval, None, by_id.get(approval.source_cue), CAPTION_MISSING))
    words = query.casefold().split()
    if words:
        rows = [
            row for row in rows
            if all(word in " ".join((
                row.cue_id, row.approval.reviewer if row.approval else "",
                row.approval.source_text if row.approval else "",
                row.cue.text if row.cue else "",
                row.source.text if row.source else "",
            )).casefold() for word in words)
        ]
    if state is not None:
        rows = [row for row in rows if row.state == state]
    order = {name: index for index, name in enumerate(
        (CAPTION_MISSING, SOURCE_MISSING, BOTH_CHANGED, SOURCE_CHANGED,
         TRANSLATION_CHANGED, UNLINKED, UNREVIEWED, APPROVED))}
    rows.sort(key=lambda row: (
        order.get(row.state, len(order)),
        row.cue.start if row.cue else 10**9,
        row.cue_id,
    ))
    return tuple(rows)


def read_approvals(target):
    target = Path(target)
    if not target.exists():
        return ()
    if target.stat().st_size > 5 * 1024**2:
        raise ValueError("The translation review file exceeds 5 MiB.")
    content = json.loads(target.read_bytes())
    if not isinstance(content, dict) or content.get("format") != RECORD_FORMAT:
        raise ValueError("Unknown translation review format.")
    records = tuple(Approval(**item) for item in content["approvals"])
    if any(not isinstance(item.id, str) or not item.id or not item.reviewer.strip()
           or not item.source_fingerprint or not item.source_text for item in records):
        raise ValueError("The translation review file contains an invalid approval.")
    if len({item.id for item in records}) != len(records):
        raise ValueError("The translation review file contains repeated identifiers.")
    if len({item.cue for item in records}) != len(records):
        raise ValueError("The translation review file contains repeated caption approvals.")
    return records


def save_approvals(target, records):
    target = Path(target)
    data = {"format": RECORD_FORMAT, "approvals": [asdict(item) for item in records]}
    path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                suffix=".json", delete=False) as temp:
            path = Path(temp.name)
            json.dump(data, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
        path.replace(target)
    finally:
        if path:
            path.unlink(missing_ok=True)


def carry_approvals(records, revised_project):
    """Move approvals across a cut conform, keeping the confirmed captions' fingerprints.

    A conform keeps a caption under the same id when it survives whole and gives split
    fragments a ``parent`` pointing at the original id.  Each surviving fragment inherits
    the review history of its origin, but the fingerprints stay pinned to what the
    proofreader actually confirmed.  Retiming, splitting or a changed source therefore send
    the fragment back to the proofreader instead of carrying a false approval; an unchanged
    caption against an unchanged source remains approved.  Approvals whose caption
    disappeared stay on file and surface as missing-caption rows rather than being deleted.
    """
    fragments = {}
    for cue in revised_project.cues:
        fragments.setdefault(cue.parent or cue.id, []).append(cue)
    carried = []
    for approval in records:
        targets = fragments.get(approval.cue, ())
        if not targets:
            carried.append(approval)
            continue
        for cue in targets:
            # Re-target the record at the surviving (or split) cue and the source it now
            # pairs with, but keep every fingerprint and the seen source sentence pinned
            # to what the proofreader actually confirmed.  The state machine then detects
            # the retime/split/source edit itself instead of being handed a fresh anchor.
            source = linked_source(revised_project, cue)
            carried.append(replace(
                approval, id=uuid4().hex, cut=revised_project.version, cue=cue.id,
                language=cue.language,
                source_cue=source.id if source else approval.source_cue,
            ))
    return tuple(carried)
