"""Asking for money: the request at the till, our small payment page, and what Razorpay tells us."""

import html
import json
import secrets
from uuid import UUID

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from kosh import payments
from kosh.api import bill_shapes as shape
from kosh.api.access import address_of, biller
from kosh.api.routing import changes, database_of, reads
from kosh.core import inbox
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found
from kosh.core.redis import limit
from kosh.core.times import milliseconds, now
from kosh.counter import paying
from kosh.payments import accounts, gateway
from kosh.payments.gateway import Account

router = APIRouter()
log = structlog.get_logger("kosh")
LARGEST_NEWS = 200_000


@router.post("/payment-requests")
@changes(biller)
async def request_payment(context: Context, body: shape.PaymentWish) -> shape.PaymentRequest:
    asked = await paying.ask(context, body.bill, body.mode, body.amount, body.tip)
    return shape.PaymentRequest(
        id=asked.request, upi_link=asked.link, expires_at=milliseconds(asked.expires), is_by_hand=asked.is_by_hand
    )


@router.get("/payment-requests/{request_id}")
@reads(biller)
async def get_payment_state(context: Context, request_id: UUID) -> shape.PaymentState:
    return shape.PaymentState(status=await paying.state_of(context, request_id))


@router.post("/webhooks/razorpay", status_code=204)
async def hear_razorpay(request: Request) -> None:
    """Says only that there is news. The worker then asks Razorpay itself and compares the order and the amount."""
    body = await request.body()
    if len(body) > LARGEST_NEWS or not gateway.is_from_razorpay(body, request.headers.get("X-Razorpay-Signature", "")):
        raise Problem(400, "wrong-signature", "This did not come from Razorpay.")
    news = json.loads(body)
    payment = news.get("payload", {}).get("payment", {}).get("entity", {})
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        found = await payments.enter_by_provider(context, str(payment.get("order_id") or ""))
        if found is None:
            log.info("news about a payment that is not ours", kind=news.get("event"))
            return
        event = request.headers.get("X-Razorpay-Event-Id") or f"{news.get('event')}/{payment.get('id')}"
        if await inbox.is_new(context, "razorpay", event[:200], str(news.get("event"))):
            await context.later("payments.look", urgent=True, request=str(found))
    await context.after_saving()


# ---------- the payment page
@router.get("/pay/{key}", response_class=HTMLResponse, include_in_schema=False)
async def pay_page(request: Request, key: str) -> Response:
    await limit(f"pay:{address_of(request)}", 60, 60, "Too many tries. Wait a minute.")
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        row = await payments.enter_by_key(context, key)
        if row is None:
            raise not_found("This payment")
        name = str(await tx.value("select name from restaurants.restaurants"))
        account = await accounts.of_request(context, row)
    return _page(
        name,
        row.amount,
        row.tip,
        account,
        row.provider_order_id,
        is_open=account is not None and row.state in ("waiting", "declined") and row.expires_at > now(),
    )


@router.post("/pay/{key}/{result}", include_in_schema=False)
async def pay_result(request: Request, key: str, result: str) -> shape.PaymentState:
    """The page says that something happened. What happened, the server asks Razorpay. With the stand-in, the buttons decide."""
    await limit(f"pay:{address_of(request)}", 60, 60, "Too many tries. Wait a minute.")
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        row = await payments.enter_by_key(context, key)
        if row is None:
            raise not_found("This payment")
        context.outlet = row.outlet_id
        if row.provider == "simulated" and result in ("received", "declined"):
            gateway.simulate(row.provider_order_id, result)  # type: ignore[arg-type]
        state = await paying.state_of(context, row.id, at_once=True)
    await context.after_saving()
    return shape.PaymentState(status=state)


def _page(
    name: str, amount: int, tip: int, account: Account | None, their_order: str, *, is_open: bool
) -> HTMLResponse:
    nonce, is_razorpay = secrets.token_urlsafe(16), account is not None and account.provider == "razorpay"
    # Only money of a live account is real.
    test = " (test)" if account is None or account.is_test else ""
    checkout = json.dumps(
        {
            "key": account.key_id if account else "",
            "order_id": their_order,
            "amount": amount,
            "currency": "INR",
            "name": name,
        }
    )
    buttons = (
        '<button data-result="received">Pay</button><button class="quiet" data-result="declined">Let it fail</button>'
    )
    if is_razorpay:
        buttons = f'<button id="pay">Pay with Razorpay{test}</button>'
    if not is_open:
        buttons = "<p>This payment is over. Ask for a new code at the counter.</p>"
    script = (
        "" if not is_razorpay or not is_open else '<script src="https://checkout.razorpay.com/v1/checkout.js"></script>'
    )
    # "<" cannot end the script early, whatever the restaurant is called.
    safe = checkout.replace("<", "\\u003c")
    content = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{"Test payment" if test else "Payment"}</title><style>
body{{font:18px/1.4 system-ui,sans-serif;max-width:24rem;margin:0 auto;padding:1.5rem;color:#3b2417;background:#fffaf3}}
.test{{background:#ffe2a8;border-radius:12px;padding:.75rem 1rem;font-weight:600}}h1{{font-size:2.4rem;margin:.5rem 0}}
button{{display:block;width:100%;min-height:56px;margin:.75rem 0;border:0;border-radius:12px;background:#7a3e1d;color:#fff;font:inherit;font-weight:700}}
.quiet{{background:#eadfd3;color:inherit}}</style></head><body>
{'<p class="test">This is a test. No real money moves. Do not type a real card number.</p>' if test else ""}
<p>{html.escape(name)}</p><h1>₹{amount / 100:,.2f}</h1>{f"<p>With a tip of ₹{tip / 100:,.0f}</p>" if tip else ""}<div id="buttons">{buttons}</div><p id="result" role="status"></p>{script}
<script nonce="{nonce}">
const words = {{received: 'Paid{test}. You can put your phone away.', declined: 'It did not work. Try again.', waiting: 'Not paid yet.', expired: 'This payment is over.'}};
async function tell(result) {{
  const answer = await fetch(location.pathname + '/' + result, {{method: 'POST'}});
  const {{status}} = await answer.json();
  document.getElementById('result').textContent = words[status] ?? 'Something went wrong. Ask at the counter.';
  if (status === 'received') document.getElementById('buttons').hidden = true;
}}
for (const button of document.querySelectorAll('[data-result]')) button.onclick = () => tell(button.dataset.result);
const pay = document.getElementById('pay');
if (pay) pay.onclick = () => new Razorpay({{...{safe}, handler: () => tell('check')}}).open();
</script></body></html>"""
    answer = HTMLResponse(content)
    answer.headers["Content-Security-Policy"] = (
        f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}' https://checkout.razorpay.com;"
        " frame-src https://api.razorpay.com https://checkout.razorpay.com; connect-src 'self' https://*.razorpay.com;"
        " img-src https://*.razorpay.com data:; frame-ancestors 'none'; base-uri 'none'"
    )
    answer.headers["Referrer-Policy"] = "no-referrer"
    return answer
