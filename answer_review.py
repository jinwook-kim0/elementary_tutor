"""Check the evidence attached to a grading correction."""

import unicodedata


def evidence_in_text(evidence, text):
    def normalized(value):
        return ''.join(unicodedata.normalize('NFKC', value).split())

    quote = normalized(evidence)
    return len(quote) >= 2 and quote in normalized(text)
