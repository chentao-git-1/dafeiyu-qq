"""Owner-funded allowance in CNY cents, independent of API credit and city coins.

All writes use the caller's BEGIN IMMEDIATE transaction on the order ledger.
There is no payment API, card, bank account, or merchant token in this module.
"""
from contextlib import closing
import datetime as dt
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

TZ = dt.timezone(dt.timedelta(hours=8))
BRANDS = {'mcd': '麦当劳', 'luckin': '瑞幸'}
KINDS = {'grant': '月度零花钱', 'charge': '请客', 'refund': '退回', 'adjust': '人工核对'}


class WalletError(ValueError):
    pass


def yuan(units):
    return ('-' if units < 0 else '') + f'{abs(units) // 100}.{abs(units) % 100:02d}'


def period(at):
    return dt.datetime.fromtimestamp(at, TZ).strftime('%Y-%m')


def following(month):
    year, m = map(int, month.split('-'))
    return f'{year + (m == 12):04d}-{m % 12 + 1:02d}'


def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS pocket_rates (
        month TEXT PRIMARY KEY, units INTEGER NOT NULL CHECK(units>=0), updated INTEGER NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS pocket_entries (
        id INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, month TEXT NOT NULL,
        at INTEGER NOT NULL, kind TEXT NOT NULL, units INTEGER NOT NULL, code TEXT REFERENCES orders(code))''')
    db.execute('''CREATE TABLE IF NOT EXISTS pocket_orders (
        code TEXT PRIMARY KEY REFERENCES orders(code), cap INTEGER NOT NULL CHECK(cap>0),
        net INTEGER NOT NULL DEFAULT 0 CHECK(net BETWEEN 0 AND cap),
        stage TEXT NOT NULL CHECK(stage IN ('held','paid','released','refunded','manual')),
        revision INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL)''')


def rate(db, month):
    row = db.execute('SELECT units FROM pocket_rates WHERE month<=? ORDER BY month DESC LIMIT 1', (month,)).fetchone()
    return row[0] if row else 0


def accrue(db, now):
    """One entry per Beijing calendar month, including missed months after downtime."""
    first = db.execute('SELECT MIN(month) FROM pocket_rates').fetchone()[0]
    if not first:
        return False
    last = db.execute("SELECT MAX(month) FROM pocket_entries WHERE kind='grant'").fetchone()[0]
    cursor = following(last) if last else first
    month = period(now)
    while cursor <= month:
        units = rate(db, cursor)
        db.execute("""INSERT INTO pocket_entries(ref,month,at,kind,units)
                      VALUES(?,?,?,'grant',?)""", ('month:' + cursor, cursor, int(now), units))
        cursor = following(cursor)
    return True


def snapshot(db, now):
    if not accrue(db, now):
        return None
    month = period(now)
    balance = db.execute('SELECT COALESCE(SUM(units),0) FROM pocket_entries').fetchone()[0]
    frozen = db.execute("SELECT COALESCE(SUM(cap),0) FROM pocket_orders WHERE stage='held'").fetchone()[0]
    if balance < frozen:
        raise WalletError('账本金额需要核对。')
    return dict(month=month, monthly=rate(db, month), upcoming=rate(db, following(month)),
                balance=balance, held=frozen, available=balance - frozen)


def check(db, now, units):
    snap = snapshot(db, now)
    if snap is None:
        raise WalletError('零花钱尚未启用。')
    if type(units) is not int or units <= 0 or units > snap['available']:
        raise WalletError('这笔请客超过听澜可用的零花钱，未改为普通代点。')


def hold(db, now, code, units):
    check(db, now, units)
    db.execute("INSERT INTO pocket_orders(code,cap,stage,updated) VALUES(?,?,'held',?)",
               (code, units, int(now)))


def settle(db, now, code, event, amount=None, revision=None):
    """A merchant status may settle a hold only once. Corrections set an absolute net amount."""
    row = db.execute('SELECT * FROM pocket_orders WHERE code=?', (code,)).fetchone()
    if not row:
        if event == 'manual':
            raise WalletError('没有找到这份请客记录。')
        return None
    stage = row['stage']
    if event == 'manual':
        if type(revision) is not int or revision != row['revision']:
            raise WalletError('这笔记录已更新，请刷新后再核对。')
        order = db.execute('SELECT state FROM orders WHERE code=?', (code,)).fetchone()
        if not order or order[0] not in ('unknown', 'submitted'):
            raise WalletError('订单提交尚未结束。')
        next_stage = 'manual'
    elif event == 'paid' and stage == 'held' and type(amount) is int and amount > 0:
        next_stage = 'paid'
    elif event == 'cancelled' and stage == 'held':
        next_stage, amount = 'released', 0
    elif event == 'refunded' and stage in ('held', 'paid'):
        next_stage, amount = 'refunded', 0
    else:
        return None
    if type(amount) is not int or not 0 <= amount <= row['cap']:
        if event == 'manual':
            raise WalletError('核对金额需在 0 和原确认金额之间。')
        return None  # An anomalous amount stays reserved for owner review.
    snap = snapshot(db, now)
    delta = row['net'] - amount
    if snap is None or snap['available'] + (row['cap'] if stage == 'held' else 0) + delta < 0:
        raise WalletError('零花钱余额不足，无法补记。')
    version = row['revision'] + 1
    db.execute('UPDATE pocket_orders SET stage=?,net=?,revision=?,updated=? WHERE code=?',
               (next_stage, amount, version, int(now), code))
    if delta:
        kind = 'adjust' if event == 'manual' else 'refund' if delta > 0 else 'charge'
        db.execute('''INSERT INTO pocket_entries(ref,month,at,kind,units,code) VALUES(?,?,?,?,?,?)''',
                   (f'order:{code}:{version}', period(now), int(now), kind, delta, code))
    return dict(stage=next_stage, delta=delta, available=snapshot(db, now)['available'])


def statement(db, now, *, local=False):
    view = snapshot(db, now)
    if not view:
        return None
    entries = db.execute('''SELECT e.kind,e.at,e.month,e.units,o.brand FROM pocket_entries e
                           LEFT JOIN orders o ON o.code=e.code ORDER BY e.id DESC LIMIT ?''',
                         (60 if local else 6,)).fetchall()
    view['history'] = [dict(at=dt.datetime.fromtimestamp(r['at'], TZ).strftime('%m-%d %H:%M'),
                         label=(r['month'] + ' ' if r['kind']=='grant' else BRANDS.get(r['brand'],'') + ' ') +
                         KINDS[r['kind']], units=r['units']) for r in entries]
    if local:
        records = db.execute('''SELECT p.*,o.brand,o.confirmed,o.state,o.progress FROM pocket_orders p
                             JOIN orders o ON p.code=o.code WHERE o.state IN ('unknown','submitted')
                             ORDER BY (p.stage='held') DESC, p.updated DESC''')
        view['orders'] = [dict(code=r['code'], revision=r['revision'], cap=r['cap'], net=r['net'],
                           stage=r['stage'], brand=BRANDS[r['brand']],
                           at=dt.datetime.fromtimestamp(r['confirmed'], TZ).strftime('%Y-%m-%d %H:%M'),
                           status=r['progress'] or '提交结果待核实') for r in records]
    return view


def report(view, details=False):
    if not view:
        return '零花钱账本还没有启用。'
    lines = ['【听澜的零花钱】', f"可用 {yuan(view['available'])} 元，待核实 {yuan(view['held'])} 元",
             f"本月发放 {yuan(view['monthly'])} 元，下月起每月 {yuan(view['upcoming'])} 元，结余累积。"]
    if details:
        for row in view['history']:
            lines.append(f"{row['at']}  {row['label']}  {('+' if row['units']>0 else '')}{yuan(row['units'])} 元")
    return '\n'.join(lines)


def admin(root, request):
    """Local console over the existing pinned SSH channel. No public write route."""
    path = root / 'orders.db'
    if path.is_symlink() or not path.is_file():
        raise WalletError('请先启动点餐服务。')
    with closing(_connect_db(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=4)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        now = int(time.time())
        current = period(now)
        op = request['action']
        if op in ('wallet_start', 'wallet_rate'):
            units = request.get('units')
            if type(units) is not int or not 0 <= units <= 10 ** 10:
                raise WalletError('请输入有效的非负金额，最多两位小数。')
            if request.get('month') != current:
                raise WalletError('月份已变化，请刷新后重新确认。')
            settings = snapshot(db, now)
            if op == 'wallet_start':
                if settings is not None:
                    raise WalletError('零花钱已启用，首月不会重复发放。')
                db.execute('INSERT INTO pocket_rates VALUES(?,?,?)', (current, units, now))
            else:
                if settings is None or request.get('previous') != settings['upcoming']:
                    raise WalletError('发放设置已变化，请刷新后核对。')
                db.execute('INSERT OR REPLACE INTO pocket_rates VALUES(?,?,?)',
                           (following(current), units, now))
        elif op == 'wallet_reconcile':
            settle(db, now, request.get('code'), 'manual', request.get('units'), request.get('revision'))
        elif op != 'wallet_view':
            raise WalletError('不支持的账本操作。')
        return dict(wallet=statement(db, now, local=True))
