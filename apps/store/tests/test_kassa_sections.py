"""Kassa sections (SPEC §40): course payments, book payments, sales and the other cash sources,
each with its own colour; the filter and the Excel export follow ?tur=."""

import datetime as dt
import io
from html import unescape

import openpyxl
import pytest
from django.urls import reverse

from apps.billing import services as billing
from apps.billing.services.payments import NO_GROUP
from apps.store import services
from apps.students import services as st

from .factories import TODAY

pytestmark = pytest.mark.django_db


def pay(actor, student, amount, method, **kw):
    return billing.payments.record_payment(
        actor=actor, student=student, amount=amount, method=method, paid_on=TODAY, **kw
    )


def sections(report):
    return {c["code"]: (c["in"], c["out"], c["count"]) for c in report["categories"]}


@pytest.fixture
def day(shop, admin_a, director, student, group, cash):
    """A course payment, a book paid later then paid, a book paid now, a counter sale and a
    payment that covers both a course and a book (oldest debt first)."""
    st.enroll(actor=admin_a, student=student, group=group, start_date=dt.date(2026, 11, 1))
    services.give_book(actor=admin_a, student=student, product=shop["book"], quantity=1)
    out = {
        "course": pay(admin_a, student, 100_000, cash, for_group=group),
        "book": pay(admin_a, student, 60_000, cash, parts=[(NO_GROUP, 60_000)]),
    }
    services.give_book(
        actor=admin_a, student=student, product=shop["book"], quantity=1, method=cash
    )
    branch = student.branch
    services.sell_items(actor=admin_a, branch=branch, lines=[(shop["small"], 2)], method=cash)
    return out


class TestSections:
    def test_each_line_lands_in_its_section(self, day, student):
        report = billing.cash.day_report(student.branch_id, TODAY)
        got = sections(report)
        assert got["course"] == (100_000, 0, 1)
        assert got["books"] == (120_000, 0, 2)  # paid later + paid on the spot
        assert got["store"] == (6_000, 0, 1)  # the counter sale only
        assert got["expenses"][2] == 0 and got["salaries"][2] == 0
        assert sum(e["signed"] for e in report["entries"]) == report["total_net"] == 226_000
        assert [e["at"] for e in report["entries"]] == sorted(e["at"] for e in report["entries"])

    def test_every_breakdown_agrees_with_the_filter(self, day, student):
        """Owner's report (15.12.2026): "Savdo" in the totals differed from the "Savdo"
        filter, and books were still counted as students' payments. The per-method lines and
        the section boxes now come from the same sections as the filter."""
        report = billing.cash.day_report(student.branch_id, TODAY)
        labels = {c["code"]: str(c["label"]) for c in report["categories"]}
        by_method = {}
        for m in report["methods"]:
            for label, amount in m["in_by"]:
                by_method[str(label)] = by_method.get(str(label), 0) + amount
        assert by_method == {
            labels["course"]: 100_000,
            labels["books"]: 120_000,
            labels["store"]: 6_000,
        }
        for c in report["categories"]:
            lines = [e for e in report["entries"] if e["category"] == c["code"]]
            assert c["net"] == sum(e["signed"] for e in lines), c["code"]
        assert sum(c["net"] for c in report["categories"]) == report["total_net"]

    def test_a_payment_for_both_is_two_lines_with_one_receipt(
        self, shop, admin_a, student, group, cash
    ):
        st.enroll(actor=admin_a, student=student, group=group, start_date=dt.date(2026, 11, 1))
        services.give_book(actor=admin_a, student=student, product=shop["book"], quantity=1)
        payment = pay(admin_a, student, 10_000_000, cash)  # oldest debt first, then Avans
        lines = billing.cash.day_report(student.branch_id, TODAY)["entries"]
        assert {(e["category"], e["amount"]) for e in lines} == {
            ("books", 60_000),
            ("course", 10_000_000 - 60_000),
        }
        assert {e["receipt"] for e in lines} == {payment.receipt_number}
        assert all(e["split"] for e in lines)

    def test_a_cancelled_book_payment_stays_a_book_payment(self, day, director, student):
        billing.payments.reverse_payment(actor=director, payment=day["book"], reason="xato")
        got = sections(billing.cash.day_report(student.branch_id, TODAY))
        # SPEC §43: the cancellation takes 60 000 off Kirim, not onto Chiqim.
        assert got["books"] == (60_000, 0, 3)
        assert got["course"] == (100_000, 0, 1)


class TestCancellations:
    """Owner's report (19.12.2026): a cancelled book (or other) payment was not taken off the
    day's Kirim. Now every cancellation lowers its own side on the day it is made."""

    def test_oldest_debt_first_book_payment_cancelled(self, shop, admin_a, director, student, cash):
        services.give_book(actor=admin_a, student=student, product=shop["book"], quantity=1)
        p = pay(admin_a, student, 60_000, cash)  # no course chosen: pays the book
        billing.payments.reverse_payment(actor=director, payment=p, reason="xato")
        report = billing.cash.day_report(student.branch_id, TODAY)
        got = sections(report)
        assert got["books"] == (0, 0, 2) and got["course"] == (0, 0, 0)
        assert (report["total_in"], report["total_out"], report["total_net"]) == (0, 0, 0)

    def test_pay_now_book_cancelled(self, shop, admin_a, director, student, cash):
        sale = services.give_book(
            actor=admin_a, student=student, product=shop["book"], quantity=1, method=cash
        )
        services.reverse_sale(actor=director, sale=sale, reason="qaytardi")
        report = billing.cash.day_report(student.branch_id, TODAY)
        assert sections(report)["books"] == (0, 0, 2)
        assert (report["total_in"], report["total_out"]) == (0, 0)

    def test_counter_sale_cancelled(self, shop, admin_a, director, student, cash):
        sale = services.sell_items(
            actor=admin_a, branch=student.branch, lines=[(shop["small"], 2)], method=cash
        )
        services.reverse_sale(actor=director, sale=sale, reason="xato")
        assert sections(billing.cash.day_report(student.branch_id, TODAY))["store"] == (0, 0, 2)

    def test_refund_stays_real_money_out(self, shop, admin_a, director, student, cash):
        pay(director, student, 50_000, cash)  # no charges: all Avans
        billing.payments.refund(
            actor=director, student=student, amount=50_000, method=cash, reason="qaytardi"
        )
        report = billing.cash.day_report(student.branch_id, TODAY)
        assert (report["total_in"], report["total_out"]) == (50_000, 50_000)

    def test_an_earlier_days_payment_cancelled_today(self, shop, admin_a, director, student, cash):
        """Today loses the money (owner's choice); the earlier day stays as it was."""
        yesterday = TODAY - dt.timedelta(days=1)
        p = billing.payments.record_payment(
            actor=admin_a, student=student, amount=40_000, method=cash, paid_on=yesterday
        )
        pay(admin_a, student, 100_000, cash)
        billing.payments.reverse_payment(actor=director, payment=p, reason="xato")
        today = billing.cash.day_report(student.branch_id, TODAY)
        assert (today["total_in"], today["total_out"], today["total_net"]) == (60_000, 0, 60_000)
        assert billing.cash.day_report(student.branch_id, yesterday)["total_in"] == 40_000

    def test_method_breakdown_follows(self, shop, admin_a, director, student, cash):
        services.give_book(actor=admin_a, student=student, product=shop["book"], quantity=1)
        p = pay(admin_a, student, 60_000, cash)
        pay(admin_a, student, 1_000, cash)
        billing.payments.reverse_payment(actor=director, payment=p, reason="xato")
        report = billing.cash.day_report(student.branch_id, TODAY)
        cash_row = next(m for m in report["methods"] if m["method"].pk == cash.pk)
        assert (cash_row["in"], cash_row["out"]) == (1_000, 0)
        assert sum(a for _label, a in cash_row["in_by"]) == 1_000

    def test_a_refund_is_course_money_out(self, day, director, student, cash):
        pay(director, student, 5_000_000, cash)  # more than the debt: Avans
        billing.payments.refund(
            actor=director, student=student, amount=50_000, method=cash, reason="qaytardi"
        )
        assert sections(billing.cash.day_report(student.branch_id, TODAY))["course"][1] == 50_000


class TestScreen:
    def url(self, student, **q):
        query = "&".join(f"{k}={v}" for k, v in {"filial": student.branch_id, **q}.items())
        return f"{reverse('billing:cash')}?{query}"

    def test_all_shows_every_line_with_its_label(self, client, admin_a, day, student):
        client.force_login(admin_a)
        html = unescape(client.get(self.url(student)).content.decode())
        for label in ("Kurs to'lovlari", "Kitob to'lovlari", "Savdo"):
            assert label in html
        assert "border-l-violet-500" in html and "border-l-amber-500" in html
        assert "border-l-sky-500" in html

    def test_a_filter_keeps_only_its_lines(self, client, admin_a, day, student):
        client.force_login(admin_a)
        response = client.get(self.url(student, tur="kitob"))
        entries = response.context["entries"]
        assert len(entries) == 2 and {e["category"] for e in entries} == {"books"}
        assert response.context["current"]["net"] == 120_000
        assert "0,5 L suv" not in response.content.decode()

    def test_section_boxes_link_to_their_filter(self, client, admin_a, day, student):
        client.force_login(admin_a)
        html = unescape(client.get(self.url(student)).content.decode())
        assert "&tur=kitob#operatsiyalar" in html and "&tur=savdo#operatsiyalar" in html
        assert "O'quvchilar to'lovlari" not in html  # books are no longer inside it

    def test_unknown_filter_shows_everything(self, client, admin_a, day, student):
        client.force_login(admin_a)
        assert len(client.get(self.url(student, tur="yoq")).context["entries"]) == 4

    def test_excel_follows_the_filter(self, client, admin_a, day, student):
        client.force_login(admin_a)
        response = client.get(self.url(student, tur="kurs", excel=1))
        sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
        rows = [r for r in sheet.iter_rows(values_only=True) if r[0] and r[0] != sheet.title]
        body = [r for r in rows if isinstance(r[6], int)]
        assert [r[6] for r in body] == [100_000, 100_000]  # the line and the total
        assert body[0][3] == "Kurs to'lovlari"
