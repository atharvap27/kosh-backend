import asyncio

from kosh.core import jobs
from tests.conftest import Restaurant


async def test_a_new_owner_registers_and_comes_back(restaurant, browser, phones):
    owner = await restaurant.office.get("/office/session")
    assert "sales.see" in owner.pop("rights")
    assert owner == {
        "name": "Asha Rao", "mobile": restaurant.mobile, "restaurant": "Test Kitchen", "outlet": "",
        "stepsLeft": ["restaurant", "menu", "tables", "devices", "staff", "payments"], "role": "Owner",
    }  # fmt: skip
    await restaurant.office.do("DELETE", "/office/session")
    assert await restaurant.office.get("/office/session") is None

    # Half a minute later, on another browser.
    phones.codes.clear()
    await _forget_times(restaurant)
    office = browser("office")
    assert await office.do("POST", "/office/codes", {"mobile": f"+91 {restaurant.mobile}"}) is True
    assert (await office.get("/office/codes/current"))["mobile"] == restaurant.mobile
    assert await office.do("POST", "/office/session", {"code": phones.codes[restaurant.mobile]}) == {"status": "ok"}
    assert (await office.get("/office/session"))["restaurant"] == "Test Kitchen"


async def test_a_number_is_known_or_taken(restaurant, browser):
    office = browser("office")
    assert await office.do("POST", "/office/codes", {"mobile": "9000000001"}) is False
    new = {"owner": "B", "restaurant": "B", "city": "Pune", "mobile": restaurant.mobile}
    assert await office.do("POST", "/office/registrations", new) is False


async def test_three_wrong_codes_need_a_new_one(browser, phones):
    new = Restaurant(browser, phones)
    await new.office.do(
        "POST", "/office/registrations", {"owner": "A", "restaurant": "A", "city": "A", "mobile": new.mobile}
    )
    right = phones.codes[new.mobile]
    wrong = "000000" if right != "000000" else "111111"
    assert await new.type_code(wrong) == {"status": "wrong", "triesLeft": 2}
    assert await new.type_code(wrong) == {"status": "wrong", "triesLeft": 1}
    assert await new.type_code(wrong) == {"status": "expired"}
    assert await new.type_code(right) == {"status": "expired"}


async def test_a_code_works_once_only_in_its_browser_and_ten_minutes(browser, phones, admin):
    new = Restaurant(browser, phones)
    await new.office.do(
        "POST", "/office/registrations", {"owner": "A", "restaurant": "A", "city": "A", "mobile": new.mobile}
    )
    code = phones.codes[new.mobile]
    assert await browser("office").do("POST", "/office/session", {"code": code}) == {"status": "expired"}
    await admin(f"update identity.sign_in_codes set expires_at = now() where mobile = '{new.mobile}'")
    assert await new.type_code(code) == {"status": "expired"}

    await _forget_times(new)
    await new.office.do("POST", "/office/codes/current/again")
    assert phones.codes[new.mobile] != code
    # Two taps at once make one restaurant.
    answers = await asyncio.gather(*(new.type_code(phones.codes[new.mobile]) for _ in range(2)))
    assert sorted(each["status"] for each in answers) == ["expired", "ok"]


async def test_codes_are_limited(browser, phones, admin):
    office = browser("office")
    new = {"owner": "A", "restaurant": "A", "city": "A", "mobile": "9000000002"}
    assert (await office.ask("POST", "/office/registrations", new)).status_code == 200
    assert (await office.ask("POST", "/office/registrations", new)).status_code == 429, "again within 30 seconds"
    for _ in range(2):
        await admin(
            "update identity.sign_in_codes set asked_at = asked_at - interval '1 minute' where mobile = '9000000002'"
        )
        assert (await office.ask("POST", "/office/registrations", new)).status_code == 200
    await admin(
        "update identity.sign_in_codes set asked_at = asked_at - interval '1 minute' where mobile = '9000000002'"
    )
    answer = await office.ask("POST", "/office/registrations", new)
    assert answer.status_code == 429, "the fourth in 15 minutes"
    assert answer.json()["detail"] == "Too many codes were sent to this number. Try again in 15 minutes."


async def test_the_screen_hears_when_whatsapp_fails(browser, phones):
    phones.broken = True
    new = {"owner": "A", "restaurant": "A", "city": "A", "mobile": "9000000003"}
    answer = await browser("office").ask("POST", "/office/registrations", new)
    assert (answer.status_code, answer.json()["code"]) == (503, "message-failed")


async def test_only_a_hash_of_the_code_is_stored(browser, phones, database):
    new = Restaurant(browser, phones)
    await new.office.do(
        "POST", "/office/registrations", {"owner": "A", "restaurant": "A", "city": "A", "mobile": new.mobile}
    )
    async with database.transaction() as tx:
        row = await tx.one(
            "select row_to_json(c)::text as all, code_hash from identity.sign_in_codes c where mobile = :m",
            m=new.mobile,
        )
        jobs = await tx.all("select details::text from core.jobs")
    code = phones.codes[new.mobile]
    assert len(row.code_hash) == 32
    assert code not in row.all.replace(new.mobile, "")
    assert not any(f'"{code}"' in job.details for job in jobs)


async def _forget_times(restaurant):
    from tests.conftest import DATABASE, as_admin

    await as_admin(
        f"update identity.sign_in_codes set asked_at = asked_at - interval '1 minute' where mobile = '{restaurant.mobile}'",
        DATABASE,
    )


async def test_a_code_is_sent_once_even_while_the_worker_is_down(browser, phones, database, monkeypatch):
    waiting = []

    async def nobody_there(job, queue):
        waiting.append(job)

    monkeypatch.setattr(jobs, "hand_over", nobody_there)
    new = Restaurant(browser, phones)
    office = new.office
    await office.do(
        "POST", "/office/registrations", {"owner": "A", "restaurant": "A", "city": "A", "mobile": new.mobile}
    )
    code = phones.codes.pop(new.mobile)
    # The worker is back and finds the job too.
    await jobs.do(database, waiting[0])
    assert phones.codes == {}
    assert await new.type_code(code) == {"status": "ok"}
