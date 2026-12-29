"""Apple apps for agents: Calendar, Reminders and Notes on this Mac.

Uses JavaScript for Automation (osascript -l JavaScript). The values an
agent gives (titles, dates, search text) are passed as program arguments,
never pasted into the script, so they cannot change what the script does
(each one gets a fixed first letter, so none can look like an osascript option).

* apple_read (risk "read"): upcoming calendar events, open reminders, search
  notes, read one note. Personal data, so it is only on for agents you give
  it to, and the output is fenced as outside text like web pages.
* apple_write (risk "send"): add a reminder, a calendar event or a note.
  Always waits for your OK; you can edit the text in Approvals first.

The first use makes macOS ask "Python wants to control Calendar/Reminders/
Notes": allow it once (System Settings › Privacy & Security › Automation).
"""
import asyncio
import json
import re
import sys
from datetime import datetime

runner = None            # tests: async fn(argv) -> (code, out)
MAX_ITEMS = 40

READ_ACTIONS = ("calendar_events", "reminders", "notes_search", "note_read")
WRITE_ACTIONS = ("add_reminder", "add_event", "add_note")


class AppleError(Exception):
    pass


# Each script reads its inputs from argv (run(argv)) and prints JSON.
SCRIPTS = {
    "calendar_events": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const days = parseInt(argv[0] || '7'), max = parseInt(argv[1] || '40');
  const app = Application('Calendar');
  const from = new Date(), to = new Date(from.getTime() + days * 86400000);
  const out = [];
  for (const cal of app.calendars()) {
    let evs = [];
    try { evs = cal.events.whose({_and: [{startDate: {_greaterThan: from}}, {startDate: {_lessThan: to}}]})(); } catch (e) { continue; }
    for (const ev of evs) {
      out.push({calendar: cal.name(), title: ev.summary(), start: iso(ev.startDate()),
                end: iso(ev.endDate()), location: ev.location() || '', all_day: ev.alldayEvent()});
    }
  }
  out.sort((a, b) => a.start < b.start ? -1 : 1);
  return JSON.stringify(out.slice(0, max));
}""",
    "reminders": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const max = parseInt(argv[0] || '40'), only = argv[1] || '';
  const app = Application('Reminders');
  const out = [];
  for (const list of app.lists()) {
    if (only && list.name() !== only) continue;
    for (const r of list.reminders.whose({completed: false})()) {
      const due = r.dueDate();
      out.push({list: list.name(), title: r.name(), due: due ? iso(due) : null, notes: (r.body() || '').slice(0, 300)});
      if (out.length >= max) return JSON.stringify(out);
    }
  }
  return JSON.stringify(out);
}""",
    "notes_search": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const q = (argv[0] || '').toLowerCase(), max = parseInt(argv[1] || '20');
  const app = Application('Notes');
  const out = [];
  for (const n of app.notes()) {
    const name = n.name(), text = n.plaintext();
    if (!q || name.toLowerCase().includes(q) || text.toLowerCase().includes(q)) {
      out.push({title: name, modified: iso(n.modificationDate()), preview: text.slice(0, 200)});
      if (out.length >= max) break;
    }
  }
  return JSON.stringify(out);
}""",
    "note_read": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const app = Application('Notes');
  const hits = app.notes.whose({name: argv[0]})();
  if (!hits.length) return JSON.stringify({error: 'No note with that title'});
  const n = hits[0];
  return JSON.stringify({title: n.name(), modified: iso(n.modificationDate()), text: n.plaintext().slice(0, 20000)});
}""",
    "add_reminder": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const app = Application('Reminders');
  const list = argv[2] ? app.lists.byName(argv[2]) : app.defaultList();
  const props = {name: argv[0]};
  if (argv[1]) props.dueDate = new Date(argv[1]);
  if (argv[3]) props.body = argv[3];
  const r = app.Reminder(props);
  list.reminders.push(r);
  return JSON.stringify({ok: true, list: list.name(), title: argv[0]});
}""",
    "add_event": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const app = Application('Calendar');
  let cal = null;
  if (argv[3]) { cal = app.calendars.byName(argv[3]); cal.name(); }
  else { cal = app.calendars().find(c => { try { return c.writable(); } catch (e) { return false; } }); }
  if (!cal) return JSON.stringify({error: 'No calendar you can add events to'});
  const ev = app.Event({summary: argv[0], startDate: new Date(argv[1]), endDate: new Date(argv[2])});
  if (argv[4]) ev.location = argv[4];
  cal.events.push(ev);
  return JSON.stringify({ok: true, calendar: cal.name(), title: argv[0]});
}""",
    "add_note": r"""
function run(raw) {
  const argv = raw.map(s => s.slice(1));
  const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  const app = Application('Notes');
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const body = '<h1>' + esc(argv[0]) + '</h1>' + esc(argv[1] || '').split('\n').map(l => '<div>' + (l || '<br>') + '</div>').join('');
  let folder;
  try { folder = app.defaultAccount.defaultFolder(); folder.name(); } catch (e) { folder = app.defaultAccount.folders[0]; }
  folder.notes.push(app.Note({body: body}));
  return JSON.stringify({ok: true, title: argv[0]});
}""",
}


def parse_when(value, field):
    v = str(value or "").strip()
    if not v:
        return ""
    v = v.replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v[:19], fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    raise AppleError(f"{field} must be a date like 2026-12-19 15:00")


def _s(args, key, limit=300):
    v = args.get(key)
    return "" if v is None else re.sub(r"[\x00-\x08\x0b-\x1f]", " ", str(v))[:limit]


def build(tool, args):
    """-> (action, argv list for the script). Raises AppleError on bad input."""
    action = str(args.get("action") or "")
    allowed = READ_ACTIONS if tool == "apple_read" else WRITE_ACTIONS
    if action not in allowed:
        raise AppleError("action must be one of: " + ", ".join(allowed))
    if action == "calendar_events":
        try:
            days = max(1, min(int(args.get("days") or 7), 60))
        except (TypeError, ValueError):
            raise AppleError("days must be a number")
        return action, [str(days), str(MAX_ITEMS)]
    if action == "reminders":
        return action, [str(MAX_ITEMS), _s(args, "list", 100)]
    if action == "notes_search":
        return action, [_s(args, "query", 100), "20"]
    if action == "note_read":
        if not _s(args, "title"):
            raise AppleError("Missing argument: title")
        return action, [_s(args, "title")]
    title = _s(args, "title", 200).strip()
    if not title:
        raise AppleError("Missing argument: title")
    if action == "add_reminder":
        return action, [title, parse_when(args.get("due"), "due"), _s(args, "list", 100), _s(args, "notes", 2000)]
    if action == "add_event":
        start = parse_when(args.get("start"), "start")
        end = parse_when(args.get("end"), "end") if args.get("end") else ""
        if not start:
            raise AppleError("Missing argument: start")
        if not end:
            end = datetime.fromtimestamp(datetime.strptime(start, "%Y-%m-%dT%H:%M:%S").timestamp() + 3600) \
                .strftime("%Y-%m-%dT%H:%M:%S")
        if end <= start:
            raise AppleError("end must be after start")
        return action, [title, start, end, _s(args, "calendar", 100), _s(args, "location", 200)]
    return action, [title, _s(args, "text", 20000)]


async def _osascript(argv):
    if runner is not None:
        return await runner(argv)
    if sys.platform != "darwin":
        raise AppleError("Calendar, Reminders and Notes are only on a Mac")
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 90)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise AppleError("The app did not answer in time (is a macOS permission window waiting?)")
    if proc.returncode != 0:
        msg = err.decode(errors="replace").strip()
        if "-1743" in msg or "not allowed" in msg.lower():
            raise AppleError("macOS did not allow it. Allow Python to control the app in System Settings › "
                             "Privacy & Security › Automation, then try again.")
        raise AppleError(msg[-300:] or "osascript failed")
    return 0, out.decode(errors="replace")


def _fmt(action, data):
    if isinstance(data, dict) and data.get("error"):
        raise AppleError(data["error"])
    if action == "calendar_events":
        if not data:
            return "No events in that period."
        return "\n".join(f"- {e['start'][:16].replace('T', ' ')} – {e['end'][11:16]} {e['title']}"
                         f" ({e['calendar']}{', ' + e['location'] if e.get('location') else ''})" for e in data)
    if action == "reminders":
        if not data:
            return "No open reminders."
        return "\n".join(f"- [{r['list']}] {r['title']}" + (f" (due {r['due'][:16].replace('T', ' ')})" if r.get("due") else "")
                         + (f": {r['notes']}" if r.get("notes") else "") for r in data)
    if action == "notes_search":
        if not data:
            return "No matching notes."
        return "\n".join(f"- {n['title']} ({n['modified'][:10]}): {n['preview']}" for n in data)
    if action == "note_read":
        return f"# {data['title']} ({data['modified'][:10]})\n{data['text']}"
    where = data.get("list") or data.get("calendar") or "Notes"
    return f"Added “{data.get('title')}” to {where}."


async def run(tool, args):
    action, argv = build(tool, args)
    code, out = await _osascript(["/usr/bin/osascript", "-l", "JavaScript", "-e", SCRIPTS[action], *("a" + a for a in argv)])
    try:
        data = json.loads(out.strip() or "null")
    except ValueError:
        raise AppleError("Unexpected answer from the app")
    return _fmt(action, data)
