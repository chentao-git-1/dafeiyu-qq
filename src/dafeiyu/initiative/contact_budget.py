"""One ordinary-contact budget shared by owner chats, world shares and nudges."""
import datetime as dt

BEIJING = dt.timezone(dt.timedelta(hours=8))
# A process that exits during transport may have sent its message. Its short
# reservation expires without turning an unknown outcome into a confirmed send.
LEASE_SECONDS = 180


def initialize(db):
    existing = db.execute("SELECT 1 FROM sqlite_master WHERE name='initiative_contacts' AND type='table'").fetchone()
    db.execute('''CREATE TABLE IF NOT EXISTS initiative_contacts(
        key TEXT PRIMARY KEY, reserved REAL NOT NULL, delivered REAL)''')
    db.execute('CREATE INDEX IF NOT EXISTS initiative_delivery_time ON initiative_contacts(delivered)')
    if existing:
        return
    db.execute("""INSERT OR IGNORE INTO initiative_contacts
        SELECT 'ordinary:' || day || ':' || slot, at, at FROM attempts WHERE status='sent'""")


def facts(db, now, config):
    midnight = dt.datetime.fromtimestamp(now, BEIJING).replace(hour=0,minute=0,second=0,microsecond=0)
    count, last = db.execute('SELECT count(CASE WHEN delivered>=? THEN 1 END),max(delivered) '
                             'FROM initiative_contacts WHERE delivered<=?',(midnight.timestamp(),now)).fetchone()
    return dict(initiative_today=count, minutes_since_last_initiative=None if last is None else (now-last)//60,
                daily_message_limit=max(0,config.get('initiative_daily_soft_cap',4)) or None,
                initiative_min_gap_minutes=max(0,config.get('initiative_min_gap_minutes',60)))


def available(db, now, config):
    data = facts(db,now,config)
    cap, gap = data['daily_message_limit'], data['initiative_min_gap_minutes']
    if not cap and not gap:
        return True
    pending = db.execute('SELECT count(*) FROM initiative_contacts WHERE delivered IS NULL AND reserved>?',
                         (now-LEASE_SECONDS,)).fetchone()[0]
    age = data['minutes_since_last_initiative']
    return (not cap or data['initiative_today']+pending < cap) and (not gap or not pending and (age is None or age>=gap))


def reserve(db, key, now, config):
    if not available(db, now, config):
        return False
    return bool(db.execute('INSERT OR IGNORE INTO initiative_contacts VALUES(?,?,NULL)',(key,now)).rowcount)


def settle(db, key, now, confirmed):
    if confirmed:
        db.execute('UPDATE initiative_contacts SET delivered=? WHERE key=? AND delivered IS NULL',(now,key))
    else:
        db.execute('DELETE FROM initiative_contacts WHERE key=? AND delivered IS NULL',(key,))
