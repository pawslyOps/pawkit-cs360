"""After Hours (Customer Service tab): WhatsApp that came in while nobody was on shift, and what Pawzie did with it.

Pawzie answers the Pawkit WhatsApp line whenever nobody is on shift by the CS Roster (any hour since 30 Nov). This reads
the WOZTELL log rows refresh.py already holds (the last 48 hours), keeps a small history in raw/after_hours.json, and
fills the days before that once, one Zoho call per day. Pawzie's replies are found by their fixed wording (the same
marks list as the Zoho job urgent-alert/wa_reply_autoclose.dg). Customer message text is never kept or published.
"""
import json, os
from datetime import datetime, date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "raw", "after_hours.json")
W = "woztellplatformintegration__"
START = "2026-11-30"          # Pawzie answers at any off-shift hour from this day
KEEP_DAYS = 120
INBOUND = {"TEXT", "IMAGE", "AUDIO", "VIDEO", "DOCUMENT", "STICKER"}
# Pawzie's wording: keep in step with wa_reply_autoclose.dg (marks) and Night.gs
MARKS = ("this is pawzie", "our team is back at 9am", "our team will be back online", "our team is offline right now",
         "thank you for telling us", "sorry to hear your pet", "this sounds very worrying", "noted your request about your booking",
         "open photos, voice notes or files", "thank you for thinking of pawkit", "our team is away for the night",
         "sorry to keep you waiting", "added this for our team", "back online", "offline right now", "i hope that helps")
SAFETY = "24-hour emergency vet now"
KINDS = (("Pet safety", (SAFETY, "sorry to hear your pet", "this sounds very worrying")),
         ("Booking", ("noted your request about your booking",)),
         ("Photo or file", ("open photos, voice notes or files",)),
         ("Feedback", ("thank you for telling us",)),
         ("Partnership", ("thank you for thinking of pawkit",)))
FIELDS = "From, To, Direction, Message_Type, Message_Date_time, Member_Id, Message_Data, Lead.Full_Name, Channel_Type".split(", ")


def text_of(r):
    raw = r.get(W + "Message_Data")
    try:
        return str((json.loads(raw or "null") or {}).get("text") or "")
    except (ValueError, AttributeError):
        return str(raw or "")


def digits(s):
    return "".join(ch for ch in str(s or "") if ch.isdigit())


def slim(r):
    """One log row as kept: inbound customer messages and Pawzie replies only, no message text."""
    if (r.get(W + "Channel_Type") or "whatsapp-cloud") != "whatsapp-cloud":
        return None
    d, typ, t = r.get(W + "Direction"), r.get(W + "Message_Type"), r.get(W + "Message_Date_time")
    if not t:
        return None
    if d == "In" and typ in INBOUND:
        tel = digits(r.get(W + "From"))
        return {"t": t, "d": "i", "k": r.get(W + "Member_Id") or tel, "tel": tel, "nm": r.get(W + "Lead.Full_Name")}
    if d == "Out" and typ != "TEMPLATE":
        low = text_of(r).lower()
        if any(m in low for m in MARKS):
            kind = next((k for k, ws in KINDS if any(w in low for w in ws)), "General")
            return {"t": t, "d": "o", "k": r.get(W + "Member_Id") or digits(r.get(W + "To")), "tel": digits(r.get(W + "To")),
                    "kind": kind, "safe": SAFETY in low}
    return None


def update(z, now, rows):
    """Merges the 48-hour rows into the store; fills each earlier day from START once (1 Zoho call a day)."""
    try:
        with open(STORE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    recs, filled = st.get("recs") or {}, set(st.get("filled") or [])
    last_full = (now - timedelta(days=2)).date()   # days up to this one are not wholly in the 48-hour rows
    d = date.fromisoformat(START)
    while d <= last_full:
        ds = d.isoformat()
        if ds not in filled:
            q = "select %s from %sWoztell_logs where %sMessage_Date_time between '%sT00:00:00+08:00' and '%sT23:59:59+08:00' and %sDirection in ('In', 'Out')" % (
                ", ".join(W + f for f in FIELDS), W, W, ds, ds, W)
            for r in z.all(q):
                s = slim(r)
                if s:
                    recs[r.get("id") or s["t"] + s["k"]] = s
            filled.add(ds)
        d += timedelta(days=1)
    for r in rows or []:
        s = slim(r)
        if s:
            recs[r.get("id") or s["t"] + s["k"]] = s
    cut = (now - timedelta(days=KEEP_DAYS)).isoformat()
    recs = {k: v for k, v in recs.items() if v["t"] >= cut}
    tmp = STORE + ".%d.tmp" % os.getpid()
    with open(tmp, "w") as f:
        json.dump({"recs": recs, "filled": sorted(x for x in filled if x >= cut[:10])}, f)
    os.replace(tmp, STORE)
    return sorted(recs.values(), key=lambda v: v["t"])


def shifts(roster_fn, sheet, leave, first, last):
    """{day: [(from_min, to_min), ...]} of anyone on shift, built the same way as the Zoho CS_Roster variable."""
    out, d = {}, first
    while d <= last:
        text = roster_fn(sheet, leave, d + timedelta(days=1)) or ""   # covers d - ... for four weeks
        for row in text.split(";"):
            if not row[:10] or row[:10] in out:
                continue
            spans = []
            for part in row[11:].split():
                for hrs in part.split(":", 1)[1].split("+") if ":" in part else []:
                    a, b = hrs.split("-")
                    spans.append((int(a) // 100 * 60 + int(a) % 100, int(b) // 100 * 60 + int(b) % 100))
            out[row[:10]] = spans
        d += timedelta(days=27)
    return out


def publish(z, now, rows, sheet, leave, roster_fn, skip):
    recs = update(z, now, rows)
    try:
        with open(os.path.join(HERE, "raw", "partner_phones.json")) as f:
            prov = {k for k in (json.load(f).get("p") or {}) if len(k) == 8}
    except (OSError, ValueError):
        prov = set()
    try:
        with open(os.path.expanduser("~/.config/pawkit-cs360/config.json")) as f:
            skip = set(skip) | set(json.load(f).get("_wa_ignore_numbers") or [])
    except (OSError, ValueError):
        skip = set(skip)
    first = date.fromisoformat(START)
    sh = shifts(roster_fn, sheet, leave, first, now.date())

    def off(t):
        dt = datetime.fromisoformat(t)
        day, m = dt.date().isoformat(), dt.hour * 60 + dt.minute
        if day not in sh:
            return None            # no roster for that day: leave it out rather than guess
        return not any(a <= m < b for a, b in sh[day])

    keys, names = {}, {}
    kid = lambda k: keys.setdefault(k, len(keys))
    ins, reps, last_in = [], [], {}
    for r in recs:
        if r["t"][:10] < START or r["tel"] in skip or r["tel"][-8:] in prov:
            continue
        if r["d"] == "i":
            if r.get("nm") and not str(r["nm"]).lower().startswith("unknown") and not digits(r["nm"]) == str(r["nm"]).replace(" ", "").replace("+", ""):
                names[r["k"]] = str(r["nm"]).strip()
            last_in[r["k"]] = r["t"]
            o = off(r["t"])
            if o:
                ins.append([r["t"], kid(r["k"]), 0])
        else:
            li = last_in.get(r["k"])
            secs = None
            if li:
                s = (datetime.fromisoformat(r["t"]) - datetime.fromisoformat(li)).total_seconds()
                secs = int(s) if 0 <= s <= 900 else None
            reps.append([r["t"], kid(r["k"]), names.get(r["k"]), r["tel"][-4:], secs, r["kind"], 1 if r["safe"] else 0])
    # an off-shift message counts as answered by Pawzie when Pawzie wrote in the same chat within 2 minutes after it
    by_chat = {}
    for rp in reps:
        by_chat.setdefault(rp[1], []).append(datetime.fromisoformat(rp[0]))
    for m in ins:
        t = datetime.fromisoformat(m[0])
        if any(timedelta(0) <= x - t <= timedelta(minutes=2) for x in by_chat.get(m[1], [])):
            m[2] = 1
    return {"from": START, "in": ins, "rep": reps, "as_of": now.isoformat(timespec="seconds")}
