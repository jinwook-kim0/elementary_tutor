"""Validate language notes returned in a student discussion."""

LANGUAGE_NOTE_SCHEMA = {'type': ['string', 'null']}


def checked_language_note(text, quote):
    if isinstance(quote, str) and 1 <= len(quote.strip()) <= 100 and quote.strip() in text:
        return quote.strip()
    return None
