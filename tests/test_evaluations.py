"""The accuracy test has to notice mistakes itself. It needs no Gemini here."""

from evaluations import menus, questions
from evaluations.questions import Question, Truth
from kosh.menu.importing import ReadDish

MENU = [["Paneer Tikka", "", 28000], ["Dal Makhani", "Half", 15000], ["Dal Makhani", "Full", 26000], ["Chai", "", 3000]]


def test_a_menu_is_only_right_with_every_price():
    dal = ReadDish("Dal Makhani", "Mains", "veg", 15000, [("Half", 15000), ("Full", 26000)])
    tikka, chai = ReadDish("PANEER TIKKA", "Starters", "veg", 28000), ReadDish("Chai", "Drinks", "veg", 3000)
    assert menus.score(MENU, [tikka, dal, chai]) == (4, 4, [])
    chai.price = 8000
    assert menus.score(MENU, [tikka, dal, chai]) == (3, 5, ["Chai, 30", "not on the menu: chai, 80"])
    # With a warning, someone looks at it before it is saved.
    chai.price, chai.check = None, "Price is not clear"
    assert menus.score(MENU, [tikka, dal, chai]) == (3, 4, [])


def test_an_answer_needs_the_right_number():
    asked = Question(1, "How much did we sell yesterday?", "english", "total_billed", "yesterday", "")
    choice = {"lookups": [questions.right_look_up(asked)], "cannot": ""}
    assert questions.is_right(asked, Truth([], 45231.4), "You sold **₹45,231** yesterday.", choice)
    assert not questions.is_right(asked, Truth([], 45231.4), "You sold **₹4,523** yesterday.", choice)
    unknown = asked._replace(truth="unknown")
    assert not questions.is_right(unknown, None, "Your profit was ₹45,231.", choice)
    assert questions.is_right(unknown, None, "Kosh does not know that.", {"lookups": [], "cannot": "not-in-kosh"})


def test_an_answer_needs_the_language_of_the_question():
    hindi, hinglish, english = "कल **₹45,231** की बिक्री हुई।", "Kal **₹45,231** ki sale hui.", "You sold **₹45,231**."
    for language, text in (("hindi", hindi), ("hinglish", hinglish), ("english", english)):
        assert [questions.is_in(language, each) for each in (hindi, hinglish, english)].count(True) == 1
        assert questions.is_in(language, text)


def test_there_are_a_hundred_questions():
    every = questions.every()
    assert [each.id for each in every] == list(range(1, 101))
    assert sum(each.language == "hinglish" for each in every) >= 30
    assert len(menus.cases("photo")) == len(menus.cases("hard")) == 8
