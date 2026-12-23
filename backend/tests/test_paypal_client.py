import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from app.integrations.paypal import PayPalError, fetch_transactions

START = datetime.fromisoformat("2026-03-01T00:00:00+09:00")
END = START + timedelta(days=31)


def money(value, currency="USD"):
    return {"value": value, "currency_code": currency}


def detail(txid="TX1", **changes):
    return {
        "transaction_info": {
            "transaction_id": txid,
            "transaction_event_code": "T0006",
            "transaction_status": "S",
            "transaction_initiation_date": "2026-03-01T00:00:00+0900",
            "transaction_amount": money("19.99"),
            **changes,
        }
    }


def report(*details, **meta):
    return httpx.Response(
        200,
        json={
            "transaction_details": details,
            "page": 1,
            "total_items": len(details),
            "total_pages": int(bool(details)),
            **meta,
        },
    )


class PayPalClientTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, *pages, environment="sandbox", start=START, end=END, auth=None):
        requests = self.requests = []
        replies = iter(pages)

        def handle(request):
            requests.append(request)
            if request.method == "POST":
                return auth or httpx.Response(200, json={"access_token": "private-token"})
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        result = await fetch_transactions(
            "client",
            "private-secret",
            environment,
            start,
            end,
            transport=httpx.MockTransport(handle),
        )

        return result.rows

    async def test_release_follows_posting_time_not_the_original_hold(self):
        release = detail(
            transaction_event_code="T1111",
            transaction_status="D",
            transaction_initiation_date="2026-02-13T04:30:00Z",
            transaction_updated_date="2026-03-01T04:30:00Z",
        )
        rows = await self.read(report(release, last_refreshed_datetime="2026-03-02T00:00:00Z"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["occurred_at"], datetime(2026, 3, 1, 4, 30, tzinfo=UTC))
        self.assertEqual(
            await self.read(report(release), start=START - timedelta(days=20), end=START), []
        )

    async def test_pagination_hosts_and_timezone_boundaries(self):
        first = detail(fee_amount=money("-0.30"), invoice_id="Order-123")
        first["payer_info"] = {
            "payer_name": {"given_name": "Test", "surname": "Buyer"},
            "email_address": "example@example.test",
        }
        later = detail(transaction_event_code="T1107", transaction_amount=money("-19.99"))
        outside = detail("TX2", transaction_initiation_date="2026-03-31T15:00:00Z")
        rows = await self.read(
            report(
                first,
                total_items=3,
                total_pages=2,
                links=[{"rel": "next", "href": "https://invalid.test"}],
            ),
            report(later, outside, total_items=3, total_pages=2, page=2),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["occurred_at"], START.astimezone(UTC))
        self.assertEqual(rows[0]["payer_name"], "Test Buyer")
        self.assertEqual(rows[0]["invoice_id"], "Order-123")
        self.assertEqual(rows[0]["net"], Decimal("19.69"))
        self.assertEqual(rows[0]["direction"], "income")
        self.assertEqual(rows[1]["direction"], "expense")
        self.assertEqual(rows[1]["net"], Decimal("-19.99"))
        oauth, page1, page2 = self.requests
        self.assertEqual(str(oauth.url), "https://api-m.sandbox.paypal.com/v1/oauth2/token")
        self.assertEqual(oauth.content, b"grant_type=client_credentials")
        self.assertTrue(oauth.headers["authorization"].startswith("Basic "))
        for n, req in enumerate((page1, page2), 1):
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.host, "api-m.sandbox.paypal.com")
            self.assertEqual(req.url.path, "/v1/reporting/transactions")
            self.assertEqual(req.headers["authorization"], "Bearer private-token")
            self.assertEqual(req.url.params["page"], str(n))
            self.assertEqual(req.url.params["page_size"], "500")
            self.assertEqual(req.url.params["balance_affecting_records_only"], "Y")
            self.assertEqual(req.url.params["start_date"], "2026-02-28T15:00:00Z")
            self.assertEqual(req.url.params["end_date"], "2026-03-31T15:00:00Z")
            self.assertNotIn("private", str(req.url))
        self.assertEqual(await self.read(report(), environment="live"), [])
        self.assertEqual(self.requests[1].url.host, "api-m.paypal.com")

    async def test_fees_refunds_and_currency_are_signed_once(self):
        rows = await self.read(
            report(
                detail("TX1", transaction_event_code="T0106", transaction_amount=money("-1")),
                detail("TX2", transaction_event_code="T1109", transaction_amount=money("1")),
                detail(
                    "TX3",
                    transaction_event_code="T1107",
                    transaction_amount=money("-5.00"),
                    fee_amount=money("0.046"),
                    paypal_reference_id="Original",
                ),
                detail("TX4", transaction_amount=None, fee_amount=money("-0.55")),
                detail("TX5", transaction_amount=money("500", "JPY"), fee_amount=money("-0.23")),
            )
        )
        self.assertEqual(
            [(r["currency"], r["gross"], r["fee"], r["net"]) for r in rows],
            [
                ("USD", 0, -1, -1),
                ("USD", 0, 1, 1),
                ("USD", -5, Decimal("0.046"), Decimal("-4.954")),
                ("USD", 0, Decimal("-0.55"), Decimal("-0.55")),
                ("JPY", 500, 0, 500),
                ("USD", 0, Decimal("-0.23"), Decimal("-0.23")),
            ],
        )
        self.assertEqual(rows[2]["reference_id"], "Original")

    async def test_balance_affecting_holds_and_releases_keep_their_status_and_sign(self):
        rows = await self.read(
            report(
                detail(
                    transaction_event_code="T1110",
                    transaction_status="P",
                    transaction_amount=money("-24"),
                ),
                detail(
                    transaction_event_code="T1111",
                    transaction_status="D",
                    transaction_amount=money("24"),
                ),
            )
        )
        self.assertEqual(
            [(r["status"], r["direction"], r["net"]) for r in rows],
            [("P", "expense", -24), ("D", "income", 24)],
        )

    async def test_incomplete_or_invalid_pages_never_return_partial_totals(self):
        for page in (
            report(detail(), total_items=2, total_pages=2, page=2),
            report(detail("TX2"), total_items=3, total_pages=2, page=2),
            report(detail("TX2"), total_items=2, total_pages=2, page=1),
            report(total_items=2, total_pages=2, page=2),
            httpx.Response(200, json={}),
            httpx.Response(200, text="private-token"),
            httpx.ReadTimeout("private-token"),
        ):
            with self.subTest(page=page), self.assertRaises(PayPalError) as error:
                await self.read(report(detail(), total_items=2, total_pages=2), page)
            self.assertNotIn("private", str(error.exception))

    async def test_validation_precedes_network(self):
        for options in (
            {"environment": "https://invalid.test"},
            {"start": START.replace(tzinfo=None)},
            {"end": START},
            {"end": END + timedelta(seconds=1)},
        ):
            with self.subTest(options=options), self.assertRaises(PayPalError):
                await self.read(**options)
            self.assertEqual(self.requests, [])

    async def test_no_rounding_or_invalid_report_values(self):
        for changes in (
            {"transaction_amount": money("NaN")},
            {"transaction_amount": money(10.3)},
            {"transaction_amount": money("12.000000001")},
            {"transaction_amount": money("1", "XY")},
            {"transaction_initiation_date": "2026-03-05"},
            {"transaction_status": "unknown"},
            {"transaction_id": ""},
        ):
            with self.subTest(changes=changes), self.assertRaises(PayPalError):
                await self.read(report(detail(**changes)))

    async def test_errors_are_safe_and_actionable_without_redirects(self):
        for status in (301, 401, 403, 429, 500):
            with self.subTest(status=status), self.assertRaises(PayPalError) as error:
                await self.read(
                    httpx.Response(
                        status, text="private-secret", headers={"Location": "https://invalid.test"}
                    )
                )
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(error.exception.status_code, status)
            self.assertNotIn("private", str(error.exception))
            if status == 403:
                self.assertIn("Transaction Search", str(error.exception))
        with self.assertRaisesRegex(PayPalError, "Client ID"):
            await self.read(auth=httpx.Response(401, text="private-token"))
        with self.assertRaisesRegex(PayPalError, "короткий период"):
            await self.read(httpx.Response(400, json={"name": "RESULTSET_TOO_LARGE"}))
        with self.assertRaisesRegex(PayPalError, "короткий период"):
            await self.read(report(total_items=10001, total_pages=21))
