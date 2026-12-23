"""Wake-word matching on recognised text."""

import re

# What the speech models commonly write when someone says "Aura".
SOUNDS_LIKE = {"aura": ["aura", "ora", "orra"]}
# Common mis-hearings. Too ordinary to wake on, but once the wake word was detected
# they are recognised as such at the start of the command.
MISHEARD = {"aura": ["horror", "hora", "or a", "for a", "for", "or", "nora", "laura", "aurora"]}
# Everyday words offered to the recogniser as alternatives, so that it does not
# force every sound into the wake word.
DECOYS = ["[unk]", "or", "or a", "are", "our", "hour", "the", "laura", "hey", "i", "a",
          "to", "and", "of", "restaurant", "nora", "more", "order"]


class WakeWord:
    def __init__(self, word="aura", aliases=None):
        self.word = word.lower().strip()
        names = {self.word, *SOUNDS_LIKE.get(self.word, []),
                 *(a.lower().strip() for a in aliases or [])}
        alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        self._find = re.compile(rf"\b(?:{alt})\b", re.I)
        greeting = r"^\W*(?:(?:hey|hi|ok|okay|hello)\W+)?"
        self._lead = re.compile(rf"{greeting}(?:{alt})\b\W*", re.I)
        wrong = "|".join(MISHEARD.get(self.word, [])) or alt
        self._misheard = re.compile(rf"{greeting}(?:(?:4|for)\W+)?(?:{wrong})\b\W*", re.I)

    @property
    def grammar(self):
        """Phrases for a recogniser that only listens for the wake word."""
        return [self.word, f"hey {self.word}", *(d for d in DECOYS if d != self.word)]

    def heard_in(self, text):
        return bool(self._find.search(text or ""))

    def strip(self, text):
        """Remove a leading "hey aura," from a command."""
        return self._lead.sub("", text or "", count=1).strip()

    def after(self, text):
        """What follows the wake word, given that it was just detected in the audio."""
        text = text or ""
        m = self._find.search(text)
        # written as something else: "horror turn on…", or "All right, turn on…"
        rest = text[m.end():] if m else self._misheard.sub("", text, count=1)
        if not m and rest == text:
            rest = re.sub(r"^\W*\w+(?: \w+)?,\s+(?=\w)", "", text, count=1)
        return rest.strip(" ,.!?")
