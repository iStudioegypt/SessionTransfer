"""
Session Transfer — core logic.

Talks to Pro Tools through PTSL (Pro Tools Scripting Library, gRPC on
localhost:31416) using the open-source `py-ptsl` package.

Flow:
  1. analyze_source(path)  -> opens the source session, reads every track
                              and its insert plug-ins, then closes it.
  2. load_target(path)     -> opens the target session and reads its tracks.
  3. apply(plan, options)  -> imports the chosen source tracks into the open
                              target, either as new tracks or onto existing
                              target tracks (any name mapping you like).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

COMPANY = "iStudio Egypt"
APP_NAME = "Session Transfer"

# Ruler / helper "tracks" PTSL may list that can't be transferred
_SKIP_TYPES = {"Unknown", "Tempo", "Markers", "Meter", "KeySignature",
               "ChordSymbols", "Heat", "CompLane"}

NEW_TRACK = "➕ New track"


@dataclass
class TrackInfo:
    name: str
    id: str = ""
    kind: str = ""
    fmt: str = ""
    plugins: List[str] = field(default_factory=list)
    has_clips: bool = False
    inactive: bool = False


@dataclass
class TransferOptions:
    track_data_preset: str = ""        # optional Track-Data-to-Import preset
    import_volume_automation: bool = False
    save_after: bool = False
    # Audio clips/media are never transferred — only tracks, plug-ins & settings.


# ---------------------------------------------------------------------------
# Session-info text parsing (plug-ins per track)
# ---------------------------------------------------------------------------

def parse_session_text(text: str) -> Dict[str, List[str]]:
    """Return {track name: [insert plug-ins]} from Pro Tools'
    'Export Session Info as Text' output (with track EDLs)."""
    result: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        m = re.match(r"^TRACK NAME:\s*\t?(.*)$", line)
        if m:
            current = m.group(1).strip()
            result.setdefault(current, [])
            continue
        if current is not None and line.startswith("PLUG-INS:"):
            body = line[len("PLUG-INS:"):]
            names = [p.strip() for p in body.split("\t") if p.strip()]
            result[current] = names
    return result


def parse_plugin_listing(text: str) -> List[Dict[str, str]]:
    """Session-wide plug-in list (manufacturer, name, version, format...)."""
    out: List[Dict[str, str]] = []
    lines = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines)
                     if l.strip().startswith("P L U G - I N S") or
                     l.strip().startswith("PLUG-INS LISTING"))
    except StopIteration:
        return out
    header = None
    for line in lines[start + 1:]:
        if not line.strip():
            if header:
                break
            continue
        cols = [c.strip() for c in line.split("\t")]
        if header is None:
            if any("PLUG-IN NAME" in c for c in cols):
                header = cols
            continue
        if line.startswith("T R A C K") or line.startswith("O N L I N E"):
            break
        out.append({header[i]: cols[i] for i in range(min(len(header), len(cols)))})
    return out


def hfs_to_posix(path: str) -> str:
    if path and "/" not in path and ":" in path:
        parts = path.split(":")
        return "/" + "/".join(parts[1:]) if len(parts) > 1 else path
    return path


# ---------------------------------------------------------------------------
# Name mapping planner (pure logic — unit-tested without Pro Tools)
# ---------------------------------------------------------------------------

@dataclass
class RenameStep:
    old: str
    new: str


@dataclass
class ApplyPlan:
    pre_renames: List[RenameStep]
    post_renames: List[RenameStep]
    keep_new_names: List[str]       # source names allowed to become new tracks
    mapping: Dict[str, str]          # source name -> target name or NEW_TRACK


def build_plan(mapping: Dict[str, str], source_names: List[str],
               target_names: List[str]) -> ApplyPlan:
    """
    mapping: selected source track -> existing target track name, or NEW_TRACK.

    Pro Tools 'Match Tracks' import pairs tracks by identical name, so:
      * every target track whose name equals ANY source track name but that
        the user did NOT map is parked under a temporary name;
      * every mapped target track is renamed to its source track's name;
      * after the import everything is renamed back.
    """
    mapped_targets = {t: s for s, t in mapping.items() if t != NEW_TRACK}
    if len(mapped_targets) != len([t for t in mapping.values() if t != NEW_TRACK]):
        raise ValueError("Two source tracks are mapped to the same target track.")
    for t in mapped_targets:
        if t not in target_names:
            raise ValueError(f"Target track not found: {t}")

    taken = set(target_names) | set(source_names)

    def temp_name(base: str) -> str:
        i = 1
        while True:
            cand = f"{base}~st{i}"
            if cand not in taken:
                taken.add(cand)
                return cand
            i += 1

    src_set = set(source_names)
    pre: List[RenameStep] = []
    post: List[RenameStep] = []

    # 1) park every target track that would collide with a source name
    #    (unmapped ones, and mapped ones whose name isn't their own source).
    parked: Dict[str, str] = {}
    for t in target_names:
        if t in src_set and mapped_targets.get(t) != t:
            tmp = temp_name(t)
            pre.append(RenameStep(t, tmp))
            parked[t] = tmp

    # 2) rename mapped targets to their source name
    for t, s in mapped_targets.items():
        current = parked.get(t, t)
        if current != s:
            pre.append(RenameStep(current, s))
        if s != t:
            post.append(RenameStep(s, t))

    # 3) restore parked tracks that were not mapped
    for t, tmp in parked.items():
        if t not in mapped_targets:
            post.append(RenameStep(tmp, t))

    # 4) a source track added as NEW whose name an unmapped target track
    #    is waiting to get back -> give the new one a distinct name.
    restored = {st.new for st in post}
    for s, t in mapping.items():
        if t == NEW_TRACK and s in restored:
            post.append(RenameStep(s, _free_name(f"{s} (imported)", taken)))

    # Order post renames so a name is freed before it's reused.
    post = _order_renames(post)

    keep_new = [s for s, t in mapping.items() if t == NEW_TRACK]
    return ApplyPlan(pre, post, keep_new, dict(mapping))


def _free_name(base: str, taken: set) -> str:
    cand, i = base, 2
    while cand in taken:
        cand = f"{base} {i}"
        i += 1
    taken.add(cand)
    return cand


def _order_renames(steps: List[RenameStep]) -> List[RenameStep]:
    pending = list(steps)
    ordered: List[RenameStep] = []
    while pending:
        olds = {s.old for s in pending}
        ready = [s for s in pending if s.new not in olds]
        if not ready:          # cycle — should not happen with temp names
            ready = [pending[0]]
        for s in ready:
            ordered.append(s)
            pending.remove(s)
    return ordered


# ---------------------------------------------------------------------------
# Pro Tools bridge
# ---------------------------------------------------------------------------

class ProToolsBridge:
    def __init__(self, log: Callable[[str], None] = print, engine=None):
        self.log = log
        self.engine = engine
        self.source_path = ""
        self.target_path = ""
        self.source_tracks: List[TrackInfo] = []
        self.target_tracks: List[TrackInfo] = []

    # -- connection ---------------------------------------------------------
    def connect(self) -> str:
        if self.engine is None:
            from ptsl import Engine  # imported lazily so tests run without PT
            self.engine = Engine(company_name=COMPANY, application_name=APP_NAME)
        ver = self.engine.ptsl_version()
        self.log(f"Connected to Pro Tools (PTSL version {ver}).")
        try:
            name = self.engine.session_name()
            if name:
                self.log(f"Open session: {name}")
        except Exception:
            self.log("No session is open.")
        return str(ver)

    def _pt(self):
        from ptsl import PTSL_pb2
        return PTSL_pb2

    # -- session helpers ----------------------------------------------------
    def _safe_save(self) -> bool:
        """Save the open session. PTSL save can hit a Pro Tools assertion
        (ErrType 100, Sys_FileLocMacOS) on some volumes — then fall back to
        pressing Cmd+S in Pro Tools."""
        try:
            self.engine.save_session()
            return True
        except Exception as e:
            self.log(f"⚠️ PTSL save failed ({str(e)[:60]}…) — trying Cmd+S.")
        try:
            r = subprocess.run(["osascript", "-e",
                                'tell application "Pro Tools" to activate\n'
                                'delay 0.3\n'
                                'tell application "System Events" to keystroke "s" using command down'],
                               capture_output=True, text=True, timeout=10)
            time.sleep(1.5)
            if r.returncode == 0:
                self.log("Saved with Cmd+S.")
                return True
        except Exception:
            pass
        self.log("⚠️ Could not save automatically — press Cmd+S in Pro Tools.")
        return False

    def _close_open_session(self, save: bool):
        try:
            if not self.engine.session_name():
                return
        except Exception:
            return  # no session open
        if save:
            self._safe_save()
        self.log("Closing current session…")
        with DialogWatcher(self.log):
            self.engine.close_session(save_on_close=False)
            time.sleep(0.5)

    def _open(self, path: str):
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        self.log(f"Opening {os.path.basename(path)}…")
        with DialogWatcher(self.log):
            self.engine.open_session(path)
            time.sleep(1.0)

    def _read_tracks(self, with_plugins: bool) -> List[TrackInfo]:
        pt = self._pt()
        tracks = []
        for t in self.engine.track_list():
            kind = pt.TrackType.Name(t.type) if t.type in pt.TrackType.values() else str(t.type)
            if kind in _SKIP_TYPES:
                continue
            fmt = ""
            try:
                fmt = pt.TrackFormat.Name(t.format).replace("TF_", "")
            except Exception:
                pass
            tracks.append(TrackInfo(
                name=t.name, id=t.id, kind=kind, fmt=fmt,
                has_clips=bool(t.track_attributes.contains_clips),
                inactive=t.track_attributes.is_inactive not in (0, pt.TAState_None),
            ))
        if with_plugins and tracks:
            try:
                b = self.engine.export_session_as_text()
                b.include_plugin_list()
                b.include_track_edls()
                text = b.export_string()
                per_track = parse_session_text(text)
                for tr in tracks:
                    tr.plugins = per_track.get(tr.name, [])
            except Exception as e:
                self.log(f"⚠️ Could not read plug-in list: {e}")
        return tracks

    # -- step 1 -------------------------------------------------------------
    def analyze_source(self, path: str, save_current: bool = True) -> List[TrackInfo]:
        self._close_open_session(save_current)
        self._open(path)
        self.source_path = path
        self.source_tracks = self._read_tracks(with_plugins=True)
        n_plug = sum(len(t.plugins) for t in self.source_tracks)
        self.log(f"Source: {len(self.source_tracks)} tracks, {n_plug} plug-in inserts.")
        self.engine.close_session(save_on_close=False)
        time.sleep(0.5)
        return self.source_tracks

    # -- step 2 -------------------------------------------------------------
    def _is_open(self, path: str) -> bool:
        """True if `path` is the session currently open in Pro Tools."""
        try:
            name = self.engine.session_name() or ""
            if not name:
                return False
            open_path = hfs_to_posix(self.engine.session_path() or "")
        except Exception:
            return False
        want = os.path.normpath(path)
        if open_path and os.path.normpath(open_path) == want:
            return True
        # HFS paths can lose the volume name — compare file + folder names instead
        stem = os.path.splitext(os.path.basename(want))[0]
        folder = os.path.basename(os.path.dirname(want))
        return (name == stem and
                (not open_path or os.path.basename(os.path.dirname(open_path)) == folder))

    def load_target(self, path: str) -> List[TrackInfo]:
        if self._is_open(path):
            self.log(f"Target {os.path.basename(path)} is already open — reading it.")
        else:
            self._close_open_session(save=True)
            self._open(path)
        self.target_path = path
        self.target_tracks = self._read_tracks(with_plugins=True)
        self.log(f"Target: {len(self.target_tracks)} tracks.")
        return self.target_tracks

    # -- step 2b: work on a copy named <target>_mix ----------------------
    def save_target_as_mix(self) -> str:
        """Save the open target as '<name>_mix' next to it (original stays
        untouched) and continue on the copy. If the target already ends
        with _mix it is used as is."""
        folder = os.path.dirname(self.target_path)
        stem = os.path.splitext(os.path.basename(self.target_path))[0]
        if stem.lower().endswith("_mix"):
            self.log(f"Target is already a _mix session: {stem}")
            return self.target_path
        base = stem + "_mix"
        name, i = base, 2
        while (os.path.exists(os.path.join(folder, name + ".ptx")) or
               os.path.exists(os.path.join(folder, name))):
            name = f"{base}{i}"
            i += 1
        new_path = os.path.join(folder, name + ".ptx")
        # PTSL "Save Session As" asserts on some volumes/paths, so duplicate
        # the session file on disk instead (same folder → same Audio Files,
        # exactly like Duplicate in Finder), then open the copy.
        self.log(f"Saving target as '{name}'…")
        self._close_open_session(save=False)  # just opened — nothing to save
        import shutil
        shutil.copy2(self.target_path, new_path)
        self._open(new_path)
        self.target_path = new_path
        self.target_tracks = self._read_tracks(with_plugins=True)
        self.log(f"Working on {name} (original target untouched).")
        return self.target_path

    # -- step 3 -------------------------------------------------------------
    def apply(self, mapping: Dict[str, str], opts: TransferOptions) -> str:
        if not self.source_path or not self.target_path:
            raise RuntimeError("Analyze a source and load a target first.")
        if not mapping:
            raise RuntimeError("No source tracks selected.")
        pt = self._pt()

        source_names = [t.name for t in self.source_tracks]
        target_names = [t.name for t in self.engine.track_list()
                        if pt.TrackType.Name(t.type) not in _SKIP_TYPES]
        plan = build_plan(mapping, source_names, target_names)

        before_ids = {t.id for t in self.engine.track_list()}

        for st in plan.pre_renames:
            self.log(f"Rename '{st.old}' → '{st.new}'")
            self.engine.rename_target_track(st.old, st.new)

        created_names: List[str] = []
        try:
            # New tracks: create them EMPTY with the source name/type/format,
            # so one "Match Tracks" import fills them like existing tracks —
            # nothing is imported twice and nothing has to be deleted.
            leftover = self._create_empty_tracks(plan.keep_new_names)
            self.log("Applying track settings (Match Tracks)…")
            self._import_with_fallback(opts, self._match_enum(new_tracks=False))
            # Fallback only for track kinds that couldn't be created empty:
            # import as new (all source tracks come in; extras are deleted below).
            if leftover:
                self.log("Fallback: importing as new: " + ", ".join(leftover))
                self._import_with_fallback(opts, self._match_enum(new_tracks=True))
        finally:
            # find the brand-new tracks the import created
            after = [t for t in self.engine.track_list() if t.id not in before_ids
                     and pt.TrackType.Name(t.type) not in _SKIP_TYPES]
            wanted = set(plan.keep_new_names)
            unwanted = []
            for t in after:
                if t.name in wanted and t.name not in created_names:
                    created_names.append(t.name)
                else:
                    unwanted.append(t)
            if unwanted:
                self._delete_tracks(unwanted)
            for st in plan.post_renames:
                self.log(f"Rename '{st.old}' → '{st.new}'")
                try:
                    self.engine.rename_target_track(st.old, st.new)
                except Exception as e:
                    self.log(f"⚠️ Rename back failed ({st.old} → {st.new}): {e}")

        if opts.save_after and self._safe_save():
            self.log("Session saved.")
        applied = sum(1 for v in mapping.values() if v != NEW_TRACK)
        missing = [n for n in plan.keep_new_names if n not in created_names]
        msg = f"Done ✅  {applied} track(s) updated, {len(created_names)} new track(s) added."
        if missing:
            msg = (f"⚠️ {applied} track(s) updated, {len(created_names)} of "
                   f"{len(plan.keep_new_names)} new track(s) added.\n"
                   "NOT added: " + ", ".join(missing))
        self.log(msg)
        self.target_tracks = self._read_tracks(with_plugins=True)
        return msg

    _TT = {"AudioTrack": "TT_Audio", "Aux": "TT_Aux", "Vca": "TT_Vca",
           "Master": "TT_Master", "Midi": "TT_Midi", "Instrument": "TT_Instrument",
           "BasicFolder": "TT_BasicFolder", "RoutingFolder": "TT_RoutingFolder"}

    def _create_empty_tracks(self, names: List[str]) -> List[str]:
        """Create one empty target track per source track name.
        Returns the names that could not be created this way."""
        pt = self._pt()
        src = {t.name: t for t in self.source_tracks}
        leftover = []
        for n in names:
            t = src.get(n)
            ttype = self._TT.get(t.kind) if t else None
            if not ttype:
                leftover.append(n)
                continue
            fmt = "TF_" + (t.fmt or "None")
            base = {"number_of_tracks": 1, "track_name": n, "track_type": ttype}
            # Pro Tools is picky per track kind (VCA/Master) about which
            # fields it accepts — try a few shapes, most specific first.
            shapes = [dict(base, track_format=fmt, track_timebase="TTB_Samples"),
                      dict(base, track_format=fmt),
                      dict(base, track_timebase="TTB_Samples"),
                      dict(base),
                      dict(base, track_format="TF_Mono", track_timebase="TTB_Samples")]
            ok, err = False, None
            before = {x.id for x in self.engine.track_list()}
            for body in shapes:
                try:
                    self.engine.client.run_command(pt.CId_CreateNewTracks, body)
                except Exception as e:
                    err = e
                    continue
                made = [x for x in self.engine.track_list() if x.id not in before]
                if any(x.name == n for x in made):
                    ok = True
                    break
                if made:   # created but renamed by PT — remove and give up on it
                    self._delete_tracks(made)
                    err = RuntimeError("Pro Tools gave it another name")
                    break
            if ok:
                self.log(f"Created empty track '{n}' ({t.kind} · {t.fmt or '-'})")
            else:
                self.log(f"   couldn't create '{n}' empty ({str(err)[:90]}) — will import it")
                leftover.append(n)
        return leftover

    def _match_enum(self, new_tracks: bool) -> str:
        """Look up the real enum value name in this PTSL build
        (e.g. 'MT_MatchTracks' / 'MT_ImportAsNewTrack')."""
        # values of PTSL enum MatchTrackOptions (short form; prefix added in body())
        return "ImportAsNewTrack" if new_tracks else "MatchTracks"

    def _import_with_fallback(self, opts: "TransferOptions", match: str):
        """Send the Import (session data) command, trying several request
        shapes — Pro Tools versions differ in which fields they accept."""
        import json
        pt = self._pt()
        self.log(f"   track matching: {match}")
        preset = (opts.track_data_preset or "").strip()
        if preset.lower().endswith((".ptx", ".ptf")):
            self.log("⚠️ Track Data preset field holds a session file, not a preset — ignoring it.")
            preset = ""

        def body(vol, pre, prefixed=False, tc_start=False, with_audio=False,
                 explicit_false=True):
            def e(short, prefix):
                return prefix + short if prefixed else short
            td = {}
            if pre:
                td["track_data_preset_path"] = pre
            if explicit_false or vol:
                td["volume_automation"] = bool(vol)
            if explicit_false:
                td["clip_gain"] = False
                td["clips_and_media"] = False
            sd = {
                "audio_options": e("LinkToSourceAudio", "AMOptions_"),
                "audio_handle_size": 1000,
                "video_options": e("LinkToSourceVideo", "VMOptions_"),
                "match_options": e(match, "MTOptions_") if prefixed else "MT_" + match,
                "playlist_options": e("DoNotImport", "MPOptions_"),
                "track_data_to_import": td,
                "timecode_mapping_units": e("MaintainAbsoluteTimeCodeValues", "TCMOptions_"),
                "adjust_session_start_time_to_match_source": False,
            }
            if tc_start:
                sd["timecode_mapping_start_time"] = "00:00:00:00"
            b = {"session_path": self.source_path,
                 "import_type": "IType_Session" if prefixed else "Session",
                 "session_data": sd}
            if with_audio:
                b["audio_data"] = {}
            return b

        variants = []
        for vol in ([True, False] if opts.import_volume_automation else [False]):
            for pre in ([preset, ""] if preset else [""]):
                variants += [
                    body(vol, pre, tc_start=True),   # the shape your PT accepts
                    body(vol, pre),
                    body(vol, pre, prefixed=True, tc_start=True),
                    body(vol, pre, explicit_false=False),
                    body(vol, pre, with_audio=True),
                ]
        last = None
        for i, req in enumerate(variants, 1):
            td = req["session_data"]["track_data_to_import"]
            self.log(f"Importing session data (attempt {i}/{len(variants)}, "
                     f"preset={'yes' if td.get('track_data_preset_path') else 'no'}, "
                     f"volume automation={'yes' if td.get('volume_automation') else 'no'})…")
            try:
                with DialogWatcher(self.log):
                    self.engine.client.run_command(pt.CId_Import, req)
                self.log("Import OK.")
                return
            except Exception as e:
                last = e
                self.log(f"   failed: {e}")
        self.log("Last request sent:\n" + json.dumps(variants[-1], indent=1))
        raise last

    def _delete_tracks(self, tracks):
        pt = self._pt()
        ids = [t.id for t in tracks]
        names = [t.name for t in tracks]
        try:
            self.engine.client.run_command(pt.CId_DeleteTracks, {
                "track_ids": ids,
                "delete_track_behavior_options": {"keep_folder_members": True}})
            self.log(f"Removed {len(ids)} unselected imported track(s).")
        except Exception as e:
            self.log("⚠️ This Pro Tools version can't delete tracks via script. "
                     "Please delete these manually: " + ", ".join(names) + f"  ({e})")


# ---------------------------------------------------------------------------
# Auto-answer Pro Tools pop-ups while the app is driving it (macOS only)
# ---------------------------------------------------------------------------

_DISMISS_SCRIPT = r'''
tell application "System Events"
  if not (exists process "Pro Tools") then return ""
  tell process "Pro Tools"
    set out to ""
    repeat with w in windows
      try
        set wn to name of w
      on error
        set wn to ""
      end try
      if wn is "Session Notes" then
        if exists button "No" of w then
          click button "No" of w
          set out to out & "Session Notes → No; "
        end if
      else
        try
          set btns to name of every button of w
          if (count of btns) ≤ 3 and btns contains "OK" and ((value of attribute "AXSubrole" of w) is "AXDialog" or wn is "") then
            click button "OK" of w
            set out to out & "dialog → OK; "
          end if
        end try
      end if
    end repeat
    return out
  end tell
end tell
'''


class DialogWatcher:
    """While active, every second presses 'No' on Pro Tools' Session Notes
    window and 'OK' on simple OK-only alerts. Needs Accessibility permission
    (System Settings → Privacy & Security → Accessibility)."""
    _warned = False

    def __init__(self, log):
        self.log = log
        self._stop = threading.Event()
        self._t = None

    def __enter__(self):
        if sys.platform == "darwin":
            self._t = threading.Thread(target=self._loop, daemon=True)
            self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._t:
            self._t.join(timeout=3)
        return False

    def _loop(self):
        while not self._stop.wait(1.0):
            try:
                r = subprocess.run(["osascript", "-e", _DISMISS_SCRIPT],
                                   capture_output=True, text=True, timeout=8)
            except Exception:
                continue
            if r.returncode != 0:
                if not DialogWatcher._warned and ("1002" in r.stderr or "1719" in r.stderr
                                                  or "assistive" in r.stderr.lower()
                                                  or "not allowed" in r.stderr.lower()):
                    DialogWatcher._warned = True
                    self.log("ℹ️ To auto-click Pro Tools pop-ups, allow Session Transfer in "
                             "System Settings → Privacy & Security → Accessibility. "
                             "Until then, click them yourself.")
                continue
            if r.stdout.strip():
                self.log("Auto-answered Pro Tools pop-up: " + r.stdout.strip())
