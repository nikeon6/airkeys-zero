"""Voice dictation text rules: the words the recognizer finalized -> what
AirKeys types on the PC.

Pure logic with no I/O, imported by the app at start-up (it never loads the
speech library). One Formatter per dictation session:

    fmt = Formatter("es", commands=True, ctx=context(tail))
    kind, value = fmt.phrase("hola coma qué tal interrogación")
    # ("text", ("Hola, ¿qué tal?",)): pieces for keymap.type_text()
    # ("action", "undo_phrase" | "delete_word" | "backspace" | "undo" | "stop")

Vosk's small models give lowercase words with no punctuation, so spoken
commands give the punctuation, and the spacing and the capitals are worked
out from what AirKeys itself last typed. Enter is never a character of the
text: only the commands that end a phrase give keymap.ENTER, so a sentence
that merely contains "nueva línea" never sends a chat message or runs a
half-typed command.

Brand names the recognizers get wrong (NAMES) are put right first, before
the commands are looked for; screen_text() does the same for the words shown
while a phrase is still being heard.

Nothing here logs or keeps the text beyond the session's undo counts, and no
exception message carries a dictated word.
"""

import unicodedata

from . import keymap

ENTER = keymap.ENTER
LANGS = ("es", "en")

ACTIONS = ("undo_phrase", "delete_word", "backspace", "undo", "stop")
# The fixed keys each editing action sends: keymap.edit_reports(kind, count).
# 'undo_phrase' sends as many Backspaces as undo_phrase() returns.
ACTION_KEYS = {
    "delete_word": ("ctrl_backspace", 1),
    "backspace": ("backspace", 1),
    "undo": ("ctrl_z", 1),
}

# 'borra eso' only deletes a phrase whose typing ended this recently: after
# that the user has probably moved on (or clicked elsewhere with the PC's
# own mouse, which AirKeys cannot see).
UNDO_WINDOW = 30.0
# Per-word confidence (Vosk's 'conf', when the worker gives it) needed for a
# command that presses Enter, Backspace or Ctrl. Below it the words are typed
# as words: the safe way to fail.
CONF_COMMAND = 0.85
# A phrase of one word under this confidence is usually a key click or a
# noise, and is not typed.
CONF_SINGLE = 0.6

# Inline commands, matched anywhere in a phrase, longest first. Each gives a
# list of parts:
#   ("close", s): attaches to the previous word (no space before it)
#   ("open", s):  a space before it, none after (¿ ¡ ( and an opening quote)
#   ("join", s):  no space on either side (hyphen)
#   ("enter",):   the Enter key
_P, _C, _SC, _CO, _DOTS = ("close", "."), ("close", ","), ("close", ";"), ("close", ":"), ("close", "...")
_Q, _X = ("close", "?"), ("close", "!")
_IQ, _IX = ("open", "¿"), ("open", "¡")
_LP, _RP = ("open", "("), ("close", ")")
_LQ, _RQ = ("open", '"'), ("close", '"')
_DASH, _ENTER = ("join", "-"), ("enter",)

INLINE = {
    "es": {
        "punto": [_P], "punto y seguido": [_P], "punto final": [_P],
        "punto y aparte": [_P, _ENTER],
        "coma": [_C], "punto y coma": [_SC], "dos puntos": [_CO], "puntos suspensivos": [_DOTS],
        "abre interrogación": [_IQ], "abrir interrogación": [_IQ],
        "cierra interrogación": [_Q], "cerrar interrogación": [_Q],
        "signo de interrogación": [_Q], "interrogación": [_Q],
        "abre exclamación": [_IX], "abrir exclamación": [_IX],
        "abre admiración": [_IX], "abrir admiración": [_IX],
        "cierra exclamación": [_X], "cerrar exclamación": [_X],
        "cierra admiración": [_X], "cerrar admiración": [_X],
        "signo de exclamación": [_X], "signo de admiración": [_X], "exclamación": [_X],
        "abre paréntesis": [_LP], "abrir paréntesis": [_LP],
        "cierra paréntesis": [_RP], "cerrar paréntesis": [_RP],
        "abre comillas": [_LQ], "abrir comillas": [_LQ],
        "cierra comillas": [_RQ], "cerrar comillas": [_RQ],
        "guion": [_DASH], "guión": [_DASH],
        "nueva línea": [_ENTER], "salto de línea": [_ENTER],
        "nuevo párrafo": [_ENTER, _ENTER],
    },
    "en": {
        "period": [_P], "full stop": [_P],
        "comma": [_C], "semicolon": [_SC], "colon": [_CO],
        "question mark": [_Q], "exclamation mark": [_X], "exclamation point": [_X],
        "ellipsis": [_DOTS], "dot dot dot": [_DOTS],
        "open parenthesis": [_LP], "close parenthesis": [_RP],
        "open quote": [_LQ], "close quote": [_RQ], "unquote": [_RQ],
        "hyphen": [_DASH], "dash": [_DASH],
        "new line": [_ENTER], "new paragraph": [_ENTER, _ENTER],
    },
}
INLINE = {lang: {tuple(k.split()): v for k, v in table.items()} for lang, table in INLINE.items()}
_LONGEST = {lang: max(len(k) for k in table) for lang, table in INLINE.items()}

# Whole-phrase commands: only when they are everything that was recognized.
# Only two-word forms: a bare 'borra' or 'undo' is what a short noise most
# often turns into, and Ctrl+Z suspends the program in a terminal.
WHOLE = {
    "es": {
        "borra eso": "undo_phrase", "borrar eso": "undo_phrase",
        "borra palabra": "delete_word", "borrar palabra": "delete_word",
        "borra letra": "backspace", "borrar letra": "backspace",
        "deshacer eso": "undo",
        "terminar dictado": "stop", "parar dictado": "stop", "fin del dictado": "stop",
    },
    "en": {
        "scratch that": "undo_phrase", "delete that": "undo_phrase",
        "delete word": "delete_word", "delete letter": "backspace",
        "undo that": "undo",
        "stop dictation": "stop", "stop listening": "stop",
    },
}
WHOLE = {lang: {tuple(k.split()): v for k, v in table.items()} for lang, table in WHOLE.items()}

# A command right after one of these words is an ordinary word: 'el punto',
# 'a punto', 'en punto', 'la nueva línea', 'el signo de interrogación', 'a
# period', 'the colon', 'the question mark'. Articles, prepositions and the
# like never end a sentence, so they make any command a word.
NOT_AFTER = {
    "es": {"el", "la", "los", "las", "un", "una", "cada", "del", "al", "mi", "tu", "su", "algún",
           "ningún", "a", "en", "buen", "primer"},
    "en": {"a", "an", "the", "each", "every"},
}
# These often end a sentence ('¿quieres este?', 'what is this?', 'which
# one?'): they only make a word of a one-word command ('este punto', 'that
# period', 'trial period') or of one that presses Enter ('this new line').
NOT_AFTER_ONE = {
    "es": {"este", "esta", "ese", "esa", "aquel", "otro", "otra"},
    "en": {"this", "that", "any", "some", "no", "one", "trial", "grace", "waiting"},
}
# The same as NOT_AFTER_ONE after these two words: 'hasta cierto punto', 'el
# mismo punto' (but '¿es el mismo?'). ('cierto' and 'mismo' alone often end
# a sentence: 'es cierto', 'lo mismo'.)
NOT_AFTER_PAIRS = {
    "es": {("hasta", "cierto"), ("un", "cierto"), ("en", "cierto"),
           ("el", "mismo"), ("al", "mismo"), ("un", "mismo"), ("ese", "mismo"), ("este", "mismo")},
    "en": set(),
}
# Words that only stop one command: 'que coma', 'no coma', 'se lo coma' are
# the verb; 'ganó por dos puntos' is a score; 'puso punto final' an idiom.
NOT_AFTER_ONLY = {
    "es": {
        ("coma",): {"que", "se", "no", "lo", "le", "me", "te", "nos"},
        ("dos", "puntos"): {"por", "con", "sin", "entre", "de"},
        # 'en este punto final del proyecto': after a demonstrative it is a noun.
        ("punto", "final"): {"puso", "pone", "poner", "pongo", "ponemos", "puse", "pusieron",
                             "pondrá", "pondré", "pusimos", "ponga", "pongamos",
                             "este", "esta", "ese", "esa", "aquel", "otro", "otra"},
    },
    "en": {},
}
# A command right before one of these is a word: 'punto de vista',
# 'nueva línea de metro', 'punto clave', 'period of time'.
NOT_BEFORE = {
    "es": {"de", "clave", "débil", "fuerte", "medio", "muerto", "crítico", "álgido"},
    "en": {"of"},
}

# Brand and product names, in both languages: how they are typed <- the ways
# the recognizers write them. The name itself counts too, in any case: an
# engine that spells it right may still lower its first letter. Vosk's
# small Spanish model writes 'car putas' for 'cardputer': a swear word that
# must never be typed on the PC or shown on the screen. Matched as whole
# words, case ignored, longest first, and before the spoken commands, so a
# name's words are never a command and 'cardputer punto' is 'Cardputer.'. A
# name keeps its own capitals wherever it lands ('el AirKeys'). Add a form
# when a model is heard getting a name wrong (the last forms of a line were
# heard on the user's recording through the worker: Moonshine's 'carputter',
# 'carpurter' and 'carputa', Vosk's 'car carpenter' and 'aire kids').
NAMES = {
    "Cardputer": ("car putas", "car puta", "carputer", "carpulter", "card puter", "cardputer",
                  "carputter", "carpurter", "carputa", "car carpenter"),
    "AirKeys": ("aire kiss", "air kiss", "airkis", "air keys", "airkeys", "aire keys",
                "aire kids"),
    "M5Stack": ("m5 stack", "eme cinco stack"),
}
_NAME_FORMS = {tuple(form.lower().split()): name
               for name, forms in NAMES.items() for form in forms + (name,)}
_NAME_LONGEST = max(len(k) for k in _NAME_FORMS)
_POSSESSIVE = ("'s", "’s")     # "cardputer's": the name, then the 's

# What the PC's text ends with, as far as AirKeys knows: (needs a space before
# the next word, the next word starts a sentence).
CTX = {
    "start": (False, True),     # session start, nothing known; after an Enter
    "word": (True, False),      # after a letter, digit or closing mark
    "stop": (True, True),       # after . ? !
    "space": (False, False),    # after a space, an opening mark or a hyphen
}
CTX_ALIASES = {"unknown": "start", "line": "start", "open": "space"}

_OPENING = set("¿¡([{«-\"'")
_FILLERS = {"[unk]", "<unk>"}


def context(tail):
    """The context name for the text AirKeys last typed on the PC ('tail',
    a str or keymap.ENTER as its last piece; None or '' when unknown)."""
    if not isinstance(tail, str) or not tail or tail[-1] in "\n\r":
        return "start"
    last = tail[-1]
    if last.isspace():
        before = tail.rstrip()
        return "start" if before and before[-1] in ".?!" else "space"
    if last in ".?!":
        return "stop"
    if last == '"' or last == "'":
        # A quote right after a word closes it; after a space it opens.
        return "word" if len(tail) > 1 and not tail[-2].isspace() else "space"
    if last in _OPENING:
        return "space"
    return "word"


def as_text(pieces, enter="\n"):
    """The pieces of a phrase as one string, for the screen."""
    return "".join(enter if p is ENTER else p for p in pieces)


def _words(text):
    """The recognized words, cut down to printable characters: an engine's
    control characters or line breaks never reach the typer."""
    if not isinstance(text, str):
        return []
    clean = "".join(" " if ch.isspace() or unicodedata.category(ch)[0] in "CZ" else ch
                    for ch in unicodedata.normalize("NFC", text))
    return [w for w in clean.split() if w.lower() not in _FILLERS]


def _split(word):
    """(before, word, after): a word without the punctuation around it
    ('¿cardputer?' -> '¿', 'cardputer', '?')."""
    start, end = 0, len(word)
    while start < end and not word[start].isalnum():
        start += 1
    while end > start and not word[end - 1].isalnum():
        end -= 1
    return word[:start], word[start:end], word[end:]


def _names(words, confs=None):
    """(words, confs) with the brand names written as NAMES says. A name's
    words become one word, with the lowest of their confidences. The
    punctuation before and after a name stays; any between its words goes
    (an engine that punctuates may write 'Car, putas')."""
    parts = [_split(w) for w in words]
    out, out_confs, i = [], [], 0
    while i < len(words):
        for n in range(min(_NAME_LONGEST, len(words) - i), 0, -1):
            key = tuple(p[1].lower() for p in parts[i:i + n])
            name, after = _NAME_FORMS.get(key), parts[i + n - 1][2]
            if name is None and key[-1][-2:] in _POSSESSIVE:
                name = _NAME_FORMS.get(key[:-1] + (key[-1][:-2],))
                after = parts[i + n - 1][1][-2:] + after
            if name is not None:
                break
        else:
            n, name = 1, None
        out.append(words[i] if name is None else parts[i][0] + name + after)
        if confs is not None:
            out_confs.append(min(confs[i:i + n]))
        i += n
    return out, (out_confs if confs is not None else None)


def screen_text(text):
    """The recognized words as the screen shows them (a partial result, or a
    phrase that was not typed): cleaned as for typing and with the brand
    names put right, so a name heard as a swear word is never displayed.
    Not formatted: no commands, capitals or spacing rules. '' for none."""
    return " ".join(_names(_words(text))[0])


class _Entry:
    __slots__ = ("chars", "before", "done_at")

    def __init__(self, chars, before):
        self.chars, self.before, self.done_at = chars, before, None


class Formatter:
    """The text rules for one dictation session.

    lang: the dictation language ('es' or 'en'), which also chooses the
    commands. commands: spoken commands on (the 'voice_cmds' setting). ctx:
    a CTX name, from context() or the previous session's Formatter.ctx.
    enter: spoken Enter on; when off, 'nueva línea' and friends are words."""

    def __init__(self, lang, commands=True, ctx="start", enter=True):
        if lang not in LANGS:
            raise ValueError("unknown dictation language")
        self.lang, self.commands, self.enter = lang, bool(commands), bool(enter)
        self.space, self.cap = CTX.get(CTX_ALIASES.get(ctx, ctx), CTX["start"])
        self.history = []           # _Entry per phrase typed, oldest first
        self._next = 0
        self._ids = {}              # record() token -> _Entry
        self._edited = None         # why the history was emptied: 'manual' | 'edited'
        self._before = (self.space, self.cap)

    # ------------------------------------------------------------ context
    @property
    def ctx(self):
        for name, state in CTX.items():
            if state == (self.space, self.cap):
                return name
        return "start"

    def _set(self, state):
        self.space, self.cap = state

    # ------------------------------------------------------------- phrase
    def phrase(self, text, confs=None):
        """('text', pieces) or ('action', name) for one final result.

        pieces is a tuple of str and ENTER (empty when there is nothing to
        type). confs: Vosk's per-word confidences, if the worker gives them
        (a list as long as the words); then Enter and editing commands need
        CONF_COMMAND on every word, and a lone unsure word is dropped.
        Moonshine gives none (None): with it these two rules never apply, a
        lone word is typed and a command where it counts always counts."""
        words = _words(text)
        if confs is not None and (len(confs) != len(words)
                                  or not all(isinstance(c, (int, float)) for c in confs)):
            confs = None
        heard = len(words)
        # Names first: whatever their words are, they are typed as the name.
        words, confs = _names(words, confs)
        keys = [w.lower() for w in words]
        self._before = (self.space, self.cap)
        if not words:
            return ("text", ())
        if self.commands:
            action = WHOLE[self.lang].get(tuple(keys))
            if action and (action == "stop" or self._sure(confs, 0, len(words))):
                self._after_action(action)
                return ("action", action)
        # (Counted as heard: 'car putas' is two words heard, not a lone one.)
        if confs is not None and heard == 1 and confs[0] < CONF_SINGLE:
            return ("text", ())
        return ("text", self._format(words, self._tokens(keys, confs)))

    def _sure(self, confs, start, n):
        return confs is None or all(c >= CONF_COMMAND for c in confs[start:start + n])

    def _blocked(self, keys, i, n, parts):
        """A command at keys[i:i+n] (giving parts) that is just words in
        this sentence."""
        before = keys[i - 1] if i > 0 else None
        after = keys[i + n] if i + n < len(keys) else None
        cmd = tuple(keys[i:i + n])
        if before in NOT_AFTER[self.lang] or before in NOT_AFTER_ONLY[self.lang].get(cmd, ()):
            return True
        if n == 1 or _ENTER in parts:
            if before in NOT_AFTER_ONE[self.lang]:
                return True
            if i > 1 and tuple(keys[i - 2:i]) in NOT_AFTER_PAIRS[self.lang]:
                return True
        return after in NOT_BEFORE[self.lang]

    def _tokens(self, keys, confs):
        """[(start, n, parts or None)]: commands, and None for a word."""
        table = INLINE[self.lang] if self.commands else {}
        out, i = [], 0
        while i < len(keys):
            for n in range(min(_LONGEST[self.lang], len(keys) - i), 0, -1):
                parts = table.get(tuple(keys[i:i + n]))
                if parts:
                    break
            else:
                out.append((i, 1, None))
                i += 1
                continue
            if self._blocked(keys, i, n, parts):
                # All its words are words: 'puso punto final' must not
                # become 'puso. final'.
                out += [(i + j, 1, None) for j in range(n)]
            else:
                out.append((i, n, parts))
            i += n
        # Enter only from a command that ends the phrase (nothing but other
        # commands after it), with every word heard clearly, and while spoken
        # Enter is on. Anywhere else the command is typed as its words.
        last_word = max((k for k, t in enumerate(out) if t[2] is None), default=-1)
        tokens = []
        for k, (start, n, parts) in enumerate(out):
            if parts and _ENTER in parts and (k < last_word or not self.enter
                                              or not self._sure(confs, start, n)):
                tokens += [(start + j, 1, None) for j in range(n)]
            else:
                tokens.append((start, n, parts))
        return tokens

    def _format(self, words, tokens):
        out = []                    # str and ENTER, in order
        pending = self.cap          # the next word starts a sentence
        sentence = None             # where the current sentence's first word is in out

        def begin():
            nonlocal pending, sentence
            if pending:
                sentence, pending = len(out), False

        for start, n, parts in tokens:
            if parts is None:
                word = words[start]
                if self.lang == "en" and (word == "i" or word.startswith("i'")):
                    word = "I" + word[1:]
                if self.cap:
                    # The first letter, after any opening mark ('"vale"' ->
                    # '"Vale"', as Moonshine may write it).
                    k = len(_split(word)[0])
                    word = word[:k] + word[k:k + 1].upper() + word[k + 1:]
                if self.space:
                    out.append(" ")
                begin()
                out.append(word)
                # Marks alone ('-', '«' before Moonshine's word) do not use
                # up the sentence's capital: the next word gets it.
                self.space, self.cap = True, self.cap and not _split(word)[1]
                continue
            for part in parts:
                kind = part[0]
                if kind == "enter":
                    out.append(ENTER)
                    self.space, self.cap, pending, sentence = False, True, True, None
                elif kind == "open":
                    if self.space:
                        out.append(" ")
                    begin()
                    out.append(part[1])
                    self.space = False
                elif kind == "join":
                    out.append(part[1])
                    self.space = False
                else:               # close
                    mark = part[1]
                    if mark == "." and (self.space, self.cap) == CTX["stop"]:
                        # 'interrogación punto y aparte': '?' then Enter, not '?.'
                        continue
                    if self.lang == "es" and mark in "?!" and sentence is not None:
                        # ¿ ¡ when the whole sentence is in this phrase.
                        opener = "¿" if mark == "?" else "¡"
                        if opener not in out[sentence:]:
                            out.insert(_question_start(out, sentence), opener)
                    out.append(mark)
                    self.space = True
                    if mark[-1] in ".?!":
                        self.cap, pending, sentence = True, True, None
        return _join(out)

    def _after_action(self, action):
        """What an editing command does to the context and the history."""
        if action == "stop" or action == "undo_phrase":
            return
        # Ctrl+Backspace leaves the space before the deleted word; after
        # Ctrl+Z nothing is known.
        self._set(CTX["start"] if action == "undo" else CTX["space"])
        self._clear("edited")

    # --------------------------------------------------------- undo history
    def record(self, chars):
        """Note that the last phrase() is being typed: `chars` is typed_chars
        from keymap.type_text(). Returns a token for done() and failed()."""
        token = self._next
        self._next += 1
        entry = _Entry(max(0, int(chars)), self._before)
        self._ids[token] = entry
        if entry.chars:
            self.history.append(entry)
            self._edited = None
        return token

    def done(self, token, now):
        """Every batch of the phrase was typed ('done'), at monotonic `now`."""
        entry = self._ids.pop(token, None)
        if entry is not None:
            entry.done_at = now

    def failed(self, token, sent_chars=0):
        """The phrase's typing ended early (cancelled, lost, nolink, or Esc).
        If nothing of it reached the PC and nothing came after it, the
        context goes back to before it; otherwise nothing is known any more."""
        entry = self._ids.pop(token, None)
        if entry is None:
            return
        if sent_chars <= 0 and (not self.history or self.history[-1] is entry or not entry.chars):
            if entry in self.history:
                self.history.remove(entry)
            self._set(entry.before)
            return
        self._clear("edited")
        self._set(CTX["start"])

    def undo_phrase(self, now):
        """(backspaces, None) to delete the last dictated phrase, or
        (0, reason): 'empty' (nothing dictated), 'manual' (a key or mouse
        report from AirKeys came after it), 'edited' (an editing command or
        a cut-off typing came after it), 'pending' (still being typed), 'old'
        (typed more than UNDO_WINDOW ago)."""
        if not self.history:
            return 0, self._edited or "empty"
        entry = self.history[-1]
        if entry.done_at is None:
            return 0, "pending"
        if now - entry.done_at > UNDO_WINDOW:
            return 0, "old"
        self.history.pop()
        self._set(entry.before)
        return entry.chars, None

    def note_manual_input(self, tail=None):
        """A key or mouse report from AirKeys reached the PC (or the PC
        changed): the undo history is gone and the context is `tail`'s."""
        self._clear("manual")
        self._set(CTX[context(tail)])

    def _clear(self, why):
        if self.history or self._ids:
            self._edited = why
        self.history = []
        for entry in self._ids.values():
            entry.done_at = None
        self._ids = {}


# Words that open a question or an exclamation after a comma: 'Hola, ¿qué
# tal?', 'Si vienes, ¿me avisas?' is left whole: only these words split it.
INTERROGATIVES = {"qué", "cómo", "cuándo", "dónde", "adónde", "quién", "quiénes", "cuál",
                  "cuáles", "cuánto", "cuánta", "cuántos", "cuántas"}


def _question_start(out, sentence):
    """Where ¿ or ¡ goes in out: the sentence's first word, or the last
    interrogative word right after a comma ('Hola, ¿qué tal?')."""
    start = sentence
    for k in range(sentence + 1, len(out)):
        if out[k] != ",":
            continue
        j = k + 1
        while j < len(out) and out[j] == " ":
            j += 1
        if j >= len(out) or out[j] is ENTER:
            continue
        word = out[j].lower()
        if word in INTERROGATIVES or (word == "por" and j + 2 < len(out)
                                      and out[j + 2].lower() == "qué"):
            start = j
    return start


def _join(out):
    """Merge neighbouring strings: (str, ENTER, str...)."""
    pieces = []
    for part in out:
        if part is not ENTER and pieces and pieces[-1] is not ENTER:
            pieces[-1] += part
        else:
            pieces.append(part)
    return tuple(pieces)
