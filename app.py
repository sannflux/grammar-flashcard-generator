import hashlib
import html
import json
import os
import re
import tempfile
from typing import List, Literal

import genanki
import streamlit as st
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

DEFAULT_MODEL = "gemini-3.5-flash-lite"
CARD_TYPES = ["Fill in the blank", "Find the mistake", "Choose one", "Transform"]


class Card(BaseModel):
    card_type: Literal["Fill in the blank", "Find the mistake", "Choose one", "Transform"]
    question: str = Field(description="The exercise only, including a short instruction.")
    answer: str = Field(description="The short answer. Wrap the key words in **double asterisks**.")
    sentence: str = Field(description="The full, correct English sentence, plain text.")
    rule: str = Field(description="One short line explaining why.")


class CardSet(BaseModel):
    topic: str = Field(description="Short name of the grammar point, used as the deck name.")
    cards: List[Card]


def generate(api_key, model, user_input, level, count, card_types, language):
    prompt = f"""You are an experienced English grammar teacher writing Anki flashcards.
The learner's input is either the NAME of a grammar point or a TEXT that teaches or uses grammar.
If it is a name, use your own knowledge of that grammar point.
If it is a text, find the grammar points in it and test those, not facts about the text.

Level: {level}
Write up to {count} cards using only these types, mixed evenly: {", ".join(card_types)}.

Rules:
- Make the learner USE the grammar. Never ask for a definition or the name of a tense.
- Write new, natural, everyday sentences. Do not repeat a sentence.
- Cover different uses: positive, negative, questions, signal words, common mistakes.
- Each card has exactly ONE correct answer. Add a hint in brackets if needed, e.g. (live).
- Fill in the blank: use ___ for the gap.
- Find the mistake: show one sentence with exactly one mistake.
- Choose one: show both options like (at / in).
- Transform: say clearly what to change.
- Write the "rule" field in {language}, max 20 words. Everything else is in English."""

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=user_input,
        config=types.GenerateContentConfig(
            system_instruction=prompt,
            response_mime_type="application/json",
            response_schema=CardSet,
        ),
    )
    result = CardSet.model_validate_json(response.text)
    return result.topic, [c.model_dump() for c in result.cards[:count]]


class Verdict(BaseModel):
    number: int
    ok: bool
    problem: str = Field(description="Empty if ok, otherwise one short sentence.")


class Review(BaseModel):
    verdicts: List[Verdict]


def review(api_key, model, cards):
    """Second AI pass. Returns {card index: problem text, or "" if it passed}."""
    prompt = """You are a strict English grammar proofreader checking flashcards written by someone else.
For each card, first solve the question yourself, then compare with the given answer.
Set ok=false if any of these is true:
- the answer or the full sentence is grammatically wrong or unnatural
- another answer would also be correct (for example two tenses fit the blank)
- a "Find the mistake" question has no mistake or more than one
- the question is unclear, or the answer does not match it
- the rule is inaccurate
Return one verdict for every card number."""
    listing = json.dumps([{"number": i, **c} for i, c in enumerate(cards)], ensure_ascii=False)
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=listing,
        config=types.GenerateContentConfig(
            system_instruction=prompt,
            response_mime_type="application/json",
            response_schema=Review,
        ),
    )
    result = Review.model_validate_json(response.text)
    return {v.number: "" if v.ok else (v.problem or "Flagged by the checker.")
            for v in result.verdicts}


def plain(text):
    return re.sub(r"[^\w']+", " ", str(text or "").replace("**", "")).strip().lower()


def md_safe(text):
    """Stop Streamlit from reading ___ and similar as formatting. Keeps **bold**."""
    return re.sub(r"([\\`_#\[\]<>$~|])", r"\\\1", str(text or ""))


def to_html(text):
    safe = html.escape(str(text or "").strip())
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe).replace("\n", "<br>")


def stable_id(text):
    return int(hashlib.sha1(text.encode()).hexdigest()[:8], 16) + (1 << 30)


NOTE_TYPE = genanki.Model(
    stable_id("grammar-card-v2"),
    "Grammar Practice v2",
    fields=[{"name": n} for n in ["Question", "Answer", "Sentence", "Rule", "Type", "ShowSentence"]],
    templates=[{
        "name": "Card 1",
        "qfmt": '<div class="type">{{Type}}</div><div class="q">{{Question}}</div>',
        "afmt": '{{FrontSide}}<hr id="answer"><div class="a">{{Answer}}</div>'
                '{{#ShowSentence}}<div class="s">{{Sentence}}</div>{{/ShowSentence}}'
                '{{tts en_US:Sentence}}'
                '<div class="rule">💡 {{Rule}}</div>',
    }],
    css="""
.card { font-family: sans-serif; font-size: 20px; text-align: center; padding: 16px; }
.type { font-size: 12px; text-transform: uppercase; opacity: .6; margin-bottom: 12px; }
.q { font-size: 23px; }
.a { font-size: 23px; color: #2e9e5b; }
.s { margin: 12px 0; }
.rule { font-size: 16px; opacity: .8; margin-top: 14px; }
""",
)


def build_apkg(deck_name, cards):
    deck = genanki.Deck(stable_id(deck_name), deck_name)
    for c in cards:
        deck.add_note(genanki.Note(
            model=NOTE_TYPE,
            fields=[to_html(c[k]) for k in ["question", "answer", "sentence", "rule", "card_type"]]
                   + ["" if plain(c["answer"]) == plain(c["sentence"]) else "1"],
            guid=genanki.guid_for(deck_name, c["question"]),
        ))
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "deck.apkg")
        genanki.Package(deck).write_to_file(path)
        with open(path, "rb") as f:
            return f.read()


def main():
    st.set_page_config(page_title="Grammar to Anki", page_icon="📘")
    st.title("📘 Grammar → Anki")

    api_key = st.sidebar.text_input("Gemini API Key", type="password",
                                    value=os.getenv("GEMINI_API_KEY", ""))
    model = st.sidebar.text_input("Model", DEFAULT_MODEL)

    user_input = st.text_area("Grammar name or text",
                              placeholder="e.g. Present Perfect vs Past Simple")
    col1, col2 = st.columns(2)
    level = col1.selectbox("Level", ["Beginner", "Intermediate", "Advanced"], index=1)
    count = col2.number_input("Number of cards", 4, 40, 12)
    card_types = st.multiselect("Card types", CARD_TYPES, default=CARD_TYPES)
    indonesian = st.checkbox("Explain rules in Indonesian")

    if st.button("Generate", type="primary"):
        if not (api_key and user_input.strip() and card_types):
            st.warning("Add your API key, a grammar name or text, and at least one card type.")
        else:
            try:
                with st.spinner("Writing cards..."):
                    topic, cards = generate(
                        api_key, model, user_input.strip(), level, count, card_types,
                        "Indonesian" if indonesian else "simple English")
                try:
                    with st.spinner("Checking answers..."):
                        problems = review(api_key, model, cards)
                except Exception as e:
                    problems = {}
                    st.warning(f"The check failed, so these cards are unchecked: {e}")
                st.session_state["topic"] = topic
                st.session_state["cards"] = [
                    {**c, "problem": problems.get(i, "Not checked.")} for i, c in enumerate(cards)]
                st.session_state["run"] = st.session_state.get("run", 0) + 1
            except Exception as e:
                st.error(f"Generation failed: {e}")

    if st.session_state.get("cards"):
        run = st.session_state["run"]
        st.subheader("Check your cards")
        cards = st.session_state["cards"]
        flagged = sum(1 for c in cards if c["problem"] not in ("", "Not checked."))
        if flagged:
            st.warning(f"{flagged} card(s) were flagged and left unticked. Fix and tick them to include.")
        kept = []
        for i, card in enumerate(cards):
            with st.container(border=True):
                st.caption(f"{i + 1}. {card['card_type']}")
                body = st.empty()
                if card["problem"]:
                    st.warning(md_safe(card["problem"]))
                keep = st.checkbox("Keep", value=card["problem"] in ("", "Not checked."),
                                   key=f"keep{run}_{i}")
                with st.expander("Edit"):
                    edited = {
                        field: st.text_area(field.capitalize(), card[field], key=f"{field}{run}_{i}")
                        for field in ["question", "answer", "sentence", "rule"]
                    }
                body.markdown(f"{md_safe(edited['question'])}\n\n→ {md_safe(edited['answer'])}"
                              f"\n\n💡 {md_safe(edited['rule'])}")
            if keep:
                kept.append({**card, **edited})
        deck_name = st.text_input("Deck name", st.session_state["topic"], key=f"deck{run}").strip()
        if kept and deck_name:
            file_name = re.sub(r"[^\w -]", "", deck_name).strip() or "grammar"
            st.download_button(f"⬇️ Download .apkg ({len(kept)} cards)",
                               build_apkg(deck_name, kept), f"{file_name}.apkg",
                               "application/octet-stream")


if __name__ == "__main__":
    main()
