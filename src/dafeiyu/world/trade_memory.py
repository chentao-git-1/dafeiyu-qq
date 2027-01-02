"""Private, restart-safe receipts and reservations for the fish's vehicle trades."""
from contextlib import closing
from dafeiyu.dialogue.free_expression import fact
import hashlib
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.life.vehicle_trades import Trade, product
from dafeiyu.world.current_activity import HEADER, clock_at
from dafeiyu.world.observation import personal_fields


def ownership_time(command, overview, now):
    """An explicit ownership field can corroborate a new order after a lost receipt."""
    lines = overview.splitlines()
    header = HEADER.match(lines[0]) if lines else None
    stamp = clock_at(header[2],now) if header else None
    if not stamp or stamp.strftime("%m-%d") != header[1] or not 0<=now-stamp.timestamp()<=90:
        return 0
    value = personal_fields(overview).get(product(command), "")
    if command.startswith("trade-") and re.fullmatch(r"停在[^？。\n]{1,100}",value):
        return stamp.timestamp()
    if not command.startswith("trade-") and value in ("无","没有","未持有"):
        return stamp.timestamp()
    return 0


class TradeMemory:
    def __init__(self, path, scope):
        self.path, self.scope = path, scope
        self.local = {}  # Tests and installations without persistent storage.

    def database(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = _connect_db(self.path, timeout=2)
        db.execute("CREATE TABLE IF NOT EXISTS vehicle_trades (scope TEXT, command TEXT, occasion TEXT, "
                   "stamp REAL, status TEXT, amount INTEGER, balance INTEGER, PRIMARY KEY(scope,command,status))")
        self.path.chmod(0o600)
        return db

    def rows(self, db=None):
        if db is not None:
            return db.execute("SELECT command,occasion,stamp,status,amount,balance FROM vehicle_trades "
                              "WHERE scope=? ORDER BY stamp,rowid", (self.scope,)).fetchall()
        if self.path and self.path.is_file():
            with closing(_connect_db(self.path,timeout=2)) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='vehicle_trades'").fetchone():
                    return self.rows(conn)
        return sorted(self.local.values(), key=lambda r: r[2])

    def write(self, db, row):
        if db is None:
            self.local[row[0],row[3]] = row
        else:
            db.execute("INSERT OR REPLACE INTO vehicle_trades VALUES(?,?,?,?,?,?,?)", (self.scope,*row))

    def reserve(self, command, occasion, now, *, new_order=False, ownership_at=0):
        def claim(db):
            prior = next((r for r in reversed(self.rows(db)) if product(r[0]) == product(command)), None)
            if prior and prior[0] == command:
                if prior[3] == "pending":
                    if not new_order or prior[1] == occasion or ownership_at <= prior[2]:
                        return "车辆交易状态=前笔未确认，需查库存和流水，未发起第二笔"
                elif prior[1] == occasion or now - prior[2] < 86400 and not new_order:
                    return self.trade(prior).description() + "。这次没有重复交易。"
            self.write(db, (command,occasion,now,"pending",None,None))
            return ""
        if not self.path:
            return claim(None)
        with closing(self.database()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return claim(db)

    def finish(self, command, occasion, now, trade=None):
        def update(db):
            if db is None:
                pending = self.local.get((command,"pending"))
                if pending and pending[1] == occasion:
                    del self.local[command,"pending"]
            else:
                db.execute("DELETE FROM vehicle_trades WHERE scope=? AND command=? AND occasion=? AND status='pending'",
                           (self.scope,command,occasion))
            if trade and not any(r[0]==command and r[1]==occasion and r[3:]==("confirmed",trade.amount,trade.balance)
                                 for r in self.rows(db)):
                self.write(db, (command,occasion,now,"confirmed",trade.amount,trade.balance))
        if not self.path:
            return update(None)
        with closing(self.database()) as db, db:
            update(db)

    @staticmethod
    def trade(row):
        command, _, _, _, amount, balance = row
        return Trade("sell" if command.startswith("trade-") else "buy", product(command), amount, balance)

    def facts(self, format_time):
        facts = []
        for row in self.rows():
            if row[3] != "confirmed":
                continue
            trade = self.trade(row)
            key = hashlib.sha256(repr((self.scope,row)).encode()).hexdigest()[:16]
            facts.append(dict(id="world_action:"+key, action="车辆交易", status="confirmed", item=trade.item,
                              at=format_time(row[2]), receipt=trade.description()))
        return facts

    def wording(self, text):
        latest = next((r for r in reversed(self.rows()) if r[3]=="confirmed" and product(r[0])=="自行车"), None)
        if not latest or not latest[0].startswith("trade-"):
            return text
        # Correct an unambiguous claim about her own old bike. Preserve quoted,
        # conditional and historical speech, and other people's property.
        item = r"(?:我(?:的|那辆)?|那辆|我的那辆)?旧(?:的)?(?:自行车|单车|车)"
        denial = r"(?:还没(?:有)?卖(?:掉|出去|成)?|(?:应该|好像)?还停在车行(?:里|门口)?)"
        pattern = re.compile(r"^(?:就是|不过)?(?:还没卖成[，,]\s*)?" + item + denial +
                             r"[呢啦了]?(?:[，,]\s*我(?:这就|就去).{0,18}(?:收不收|问老板))?[。！]?$")
        parts = re.findall(r"[^。！？!?\n]+[。！？!?]*|[。！？!?\n]+",text)
        output = []
        skip_offer = False
        for part in parts:
            if pattern.fullmatch(part.strip()):
                output.append(fact("旧自行车交易",f"已卖出，收入 {latest[4]} 贝","自行车",latest[4],"贝",mode="已确认"))
                skip_offer = True
            elif skip_offer and re.fullmatch(r"\s*我这就(?:推去|去)问老板[，,]看能给多少贝[。！]?",part):
                skip_offer = False
            else:
                output.append(part)
                skip_offer = False
        return "".join(output)
