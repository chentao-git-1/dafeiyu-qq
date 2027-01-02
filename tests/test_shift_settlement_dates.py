"""Only synthetic receipts and a throwaway action database, in Beijing time."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from dafeiyu.world.current_activity import ActivityView
from dafeiyu.world.shift_work import SHANGHAI, ShiftEarnings


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=SHANGHAI).timestamp()


def paid(span="23:00–00:00", wage=57):
    return (f"下班了：在测试店打零工（{span}），处理了 4 件活、没顾上 0 件，"
            f"拿到 {wage} 贝工钱，另外拿了 3 贝小费")


def page(line, clock):
    return f"{line}\n—— 现在 {clock} · 在测试店"


class SettlementDates(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"world_invites.db"
        self.book=self.open_book()

    def open_book(self):
        book=ShiftEarnings()
        book.bind(self.path,("test-origin","test-binding"),1,0)
        return book

    def totals(self, now):
        restored=self.open_book()
        restored.sync(stamp(now))
        return {datetime.fromtimestamp(end,SHANGHAI).isoformat(timespec="minutes")[:16]:sum(amount)
                for (_,end,length),amount in restored.shifts.items() if amount is not None}

    def test_cross_year_three_channels_and_distinct_equal_pay(self):
        now=stamp("2027-01-01 01:25")
        night=paid("23:20–00:20")
        self.book.signals([dict(kind="done",t=int(stamp("2027-01-01 00:20")*1000),text=night)],now)
        self.book.timeline("01-01 周五 01:25 · 晴\n你在：测试店\n上次看过之后：\n00:20  "+night,now)
        self.book.history({"date":"2027-01-01"},page("01-01 00:20  "+night+
                          "\n今天 01:20  "+paid("00:20–01:20"),"01:25"),now)
        self.assertEqual(self.book.samples("测试店"),{60:[60,60]})
        self.assertEqual(self.totals("2027-01-01 01:25"),{"2027-01-01T00:20":60,"2027-01-01T01:20":60})

    def test_midnight_replay_does_not_create_next_years_shift(self):
        raw=page("今天 00:00  "+paid(),"23:59")
        self.book.history({},raw,stamp("2026-12-31 23:59:58"))
        self.open_book().history({},raw,stamp("2027-01-01 00:00:04"))
        self.assertEqual(self.totals("2027-01-01 00:01"),{"2026-12-31T00:00":60})

    def test_previous_days_copy_cannot_cancel_the_real_january_settlement(self):
        now=stamp("2027-01-01 00:00:04")
        self.book.signals([dict(kind="done",t=int(stamp("2027-01-01 00:00")*1000),text=paid(wage=67))],now)
        self.book.history({},page("今天 00:00  "+paid(),"23:59"),now)
        self.assertEqual(self.totals("2027-01-01 00:01"),{"2026-12-31T00:00":60,"2027-01-01T00:00":70})

    def test_delayed_regular_shift_honours_requested_day(self):
        self.book.history({"date":"2026-12-31"},page("今天 23:50  "+paid("22:50–23:50"),"23:59"),
                          stamp("2027-01-01 00:00:04"))
        self.assertEqual(self.totals("2027-01-01 00:01"),{"2026-12-31T23:50":60})

    def test_january_night_shift_seen_at_the_next_midnight(self):
        self.book.history({},page("今天 00:20  "+paid("23:20–00:20"),"23:59"),stamp("2027-01-02 00:00:04"))
        self.assertEqual(self.totals("2027-01-02 00:01"),{"2027-01-01T00:20":60})

    def test_same_day_conflicting_money_remains_excluded(self):
        now=stamp("2027-01-01 00:35")
        self.book.history({},page("昨天 00:00  "+paid()+"\n今天 00:00  "+paid(),"00:35"),now)
        self.open_book().history({},page("2027-01-01 00:00  "+paid(wage=67),"00:35"),now)
        self.open_book().history({},page("今天 00:00  "+paid(),"00:35"),now)
        self.assertEqual(self.totals("2027-01-01 00:35"),{"2026-12-31T00:00":60})

    def test_delayed_overview_cannot_create_a_payment_after_its_header(self):
        before=stamp("2026-12-31 23:59:57")
        after=stamp("2027-01-01 00:00:03")
        self.book.history({},page("2026-12-31 00:00  "+paid(),"23:59"),before)
        raw="12-31 周四 23:59 · 晴\n你在：测试店\n上次看过之后：\n00:00  "+paid()
        self.assertTrue(ActivityView().snapshot(raw,after))
        self.book.timeline(raw,after)
        self.assertEqual(self.totals("2027-01-01 00:01"),{"2026-12-31T00:00":60})

    def test_late_overview_keeps_both_days_when_the_snapshot_is_after_midnight(self):
        now=stamp("2027-01-01 00:25")
        raw=("01-01 周五 00:25 · 晴\n你在：测试店\n上次看过之后：\n23:00  "+paid("22:00–23:00")+
             "\n00:20  "+paid("23:20–00:20"))
        self.assertTrue(ActivityView().snapshot(raw,now))
        self.book.timeline(raw,now)
        self.assertEqual(self.totals("2027-01-01 00:25"),{"2026-12-31T23:00":60,"2027-01-01T00:20":60})

    def test_relative_request_uses_the_world_clock_but_explicit_day_is_fixed(self):
        now=stamp("2027-01-01 00:00:04")
        self.book.history({"date":"昨天"},page("00:00  "+paid(),"23:59"),now)
        self.book.history({"date":"2026-12-31"},page("12-31 00:00  "+paid(wage=67),"23:59"),now)
        self.assertEqual(self.totals("2027-01-01 00:01"),{"2026-12-30T00:00":60,"2026-12-31T00:00":70})

    def test_no_year_or_future_receipt_is_not_an_extra_shift(self):
        self.book.history({},page("12-31 00:00  "+paid()+"\n今天 00:20  "+paid("23:20–00:20"),"00:05"),
                          stamp("2027-01-01 00:05"))
        self.assertEqual(self.totals("2027-01-01 01:00"),{})

    def test_old_relative_page_cannot_create_a_new_settlement_after_midnight(self):
        raw=page("今天 00:20  "+paid("23:20–00:20"),"23:59")
        self.book.history({},raw,stamp("2027-01-01 23:59:59"))
        # An old footer no longer establishes the day. The fully dated record is independent.
        delayed=page("今天 00:20  "+paid("23:20–00:20")+"\n2027-01-01 23:00  "+paid("22:00–23:00",67),"23:59")
        self.open_book().history({},delayed,stamp("2027-01-02 00:25"))
        self.assertEqual(self.totals("2027-01-02 00:25"),{"2027-01-01T00:20":60,"2027-01-01T23:00":70})

    def test_ordinary_local_day_and_undecorated_history_still_work(self):
        now=stamp("2027-01-01 14:00")
        self.book.history({},page("今天 13:00  "+paid("12:00–13:00"),"14:00"),now)
        self.book.history({},"昨天 23:00  "+paid("22:00–23:00"),now)
        self.assertEqual(self.totals("2027-01-01 14:00"),{"2026-12-31T23:00":60,"2027-01-01T13:00":60})

    def test_normal_january_first_settlements_at_every_minute(self):
        # Independent one-hour shifts. The first 60 begin on December 31.
        midnight=datetime(2027,1,1,tzinfo=SHANGHAI)
        for minute in range(1440):
            end=midnight+timedelta(minutes=minute)
            start=end-timedelta(hours=1)
            text=paid(f"{start:%H:%M}–{end:%H:%M}")
            book=ShiftEarnings()
            book.history({},page(f"今天 {end:%H:%M}  "+text,end.strftime("%H:%M")),end.timestamp()+3)
            self.assertEqual(book.samples("测试店"),{60:[60]},end)
            book.signals([dict(kind="done",t=int(end.timestamp()*1000),text=text)],end.timestamp()+5)
            self.assertEqual(book.samples("测试店"),{60:[60]},end)
            self.assertEqual(next(iter(book.shifts))[1],end.timestamp(),end)


if __name__=="__main__":
    main(argv=[__file__])
