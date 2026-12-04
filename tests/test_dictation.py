import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import dictation, keymap  # noqa: E402
from airkeys.dictation import ENTER, Formatter, as_text, context, screen_text  # noqa: E402


def text(fmt, phrase, confs=None):
    kind, value = fmt.phrase(phrase, confs)
    assert kind == "text", (kind, value)
    return as_text(value, "⏎")


def es(phrase, ctx="start", **kw):
    return text(Formatter("es", ctx=ctx, **kw), phrase)


def en(phrase, ctx="start", **kw):
    return text(Formatter("en", ctx=ctx, **kw), phrase)


class InlineCommandsTest(unittest.TestCase):
    ES = {
        "punto": ".", "punto y seguido": ".", "punto final": ".", "coma": ",",
        "punto y coma": ";", "dos puntos": ":", "puntos suspensivos": "...",
        "cierra interrogación": "?", "cerrar interrogación": "?",
        "signo de interrogación": "?", "interrogación": "?",
        "cierra exclamación": "!", "cerrar exclamación": "!", "cierra admiración": "!",
        "cerrar admiración": "!", "signo de exclamación": "!", "signo de admiración": "!",
        "exclamación": "!", "cierra paréntesis": ")", "cerrar paréntesis": ")",
        "cierra comillas": '"', "cerrar comillas": '"',
    }
    EN = {
        "period": ".", "full stop": ".", "comma": ",", "semicolon": ";", "colon": ":",
        "question mark": "?", "exclamation mark": "!", "exclamation point": "!",
        "ellipsis": "...", "dot dot dot": "...", "close parenthesis": ")",
        "close quote": '"', "unquote": '"',
    }

    def test_every_spanish_closing_command(self):
        for words, mark in self.ES.items():
            got = es("vale " + words + " sí", ctx="word")
            # ? and ! with the whole sentence in the phrase also get ¿ ¡.
            self.assertTrue(got.startswith(" ") and ("vale" + mark + " ") in got.lower(), (words, got))

    def test_every_english_closing_command(self):
        for words, mark in self.EN.items():
            self.assertEqual(en("ok " + words + " yes", ctx="word").lower(), " ok" + mark + " yes",
                             words)

    def test_opening_commands(self):
        for words, mark in (("abre interrogación", "¿"), ("abrir interrogación", "¿"),
                            ("abre exclamación", "¡"), ("abrir exclamación", "¡"),
                            ("abre admiración", "¡"), ("abrir admiración", "¡"),
                            ("abre paréntesis", "("), ("abrir paréntesis", "("),
                            ("abre comillas", '"'), ("abrir comillas", '"')):
            self.assertEqual(es("dijo " + words + " hola", ctx="word"), " dijo " + mark + "hola",
                             words)
        for words, mark in (("open parenthesis", "("), ("open quote", '"')):
            self.assertEqual(en("say " + words + " hi", ctx="word"), " say " + mark + "hi")

    def test_hyphen_joins(self):
        for words in ("guion", "guión"):
            self.assertEqual(es("franco " + words + " alemán", ctx="word"), " franco-alemán")
        for words in ("hyphen", "dash"):
            self.assertEqual(en("well " + words + " known", ctx="word"), " well-known")

    def test_enter_commands_at_the_end(self):
        self.assertEqual(es("hola nueva línea"), "Hola⏎")
        self.assertEqual(es("hola salto de línea"), "Hola⏎")
        self.assertEqual(es("hola nuevo párrafo"), "Hola⏎⏎")
        self.assertEqual(es("hola punto y aparte"), "Hola.⏎")
        self.assertEqual(en("hi new line"), "Hi⏎")
        self.assertEqual(en("hi new paragraph"), "Hi⏎⏎")

    def test_enter_is_a_token_never_a_character(self):
        kind, pieces = Formatter("es").phrase("hola punto y aparte")
        self.assertEqual(pieces, ("Hola.", ENTER))
        self.assertTrue(all(p is ENTER or "\n" not in p for p in pieces))

    def test_longest_match_first(self):
        self.assertEqual(es("uno punto y coma dos"), "Uno; dos")
        self.assertEqual(es("uno punto y seguido dos"), "Uno. Dos")
        self.assertEqual(es("uno dos puntos tres"), "Uno: tres")
        self.assertEqual(es("espera puntos suspensivos"), "Espera...")
        self.assertEqual(en("wait dot dot dot"), "Wait...")
        self.assertEqual(en("stop full stop"), "Stop.")

    def test_whole_phrase_punctuation(self):
        self.assertEqual(es("punto", ctx="word"), ".")
        self.assertEqual(es("coma", ctx="word"), ",")
        self.assertEqual(en("period", ctx="word"), ".")


class WordsNotCommandsTest(unittest.TestCase):
    def test_article_and_preposition_exceptions(self):
        self.assertEqual(es("estoy a punto de acabar"), "Estoy a punto de acabar")
        self.assertEqual(es("a las tres en punto"), "A las tres en punto")
        self.assertEqual(es("el punto es este"), "El punto es este")
        self.assertEqual(es("desde mi punto de vista"), "Desde mi punto de vista")
        self.assertEqual(es("quiero que coma algo"), "Quiero que coma algo")
        self.assertEqual(es("no coma eso"), "No coma eso")
        self.assertEqual(en("a period of time"), "A period of time")
        self.assertEqual(en("it was a period"), "It was a period")
        self.assertEqual(en("the colon is long"), "The colon is long")

    def test_exceptions_apply_to_every_command(self):
        self.assertEqual(es("la nueva línea de metro"), "La nueva línea de metro")
        self.assertEqual(es("una nueva línea de productos"), "Una nueva línea de productos")
        self.assertEqual(es("el signo de interrogación"), "El signo de interrogación")
        self.assertEqual(en("a new line of shoes"), "A new line of shoes")
        self.assertEqual(en("the new paragraph"), "The new paragraph")

    def test_words_that_end_sentences_only_stop_one_word_commands(self):
        # 'this', 'that', 'one', 'este', 'otro'... often end a question or an
        # exclamation: a longer command after them is still a command.
        self.assertEqual(en("what is this question mark"), "What is this?")
        self.assertEqual(en("why did you do that question mark"), "Why did you do that?")
        self.assertEqual(en("which one question mark"), "Which one?")
        self.assertEqual(en("yes or no question mark"), "Yes or no?")
        self.assertEqual(en("is there any question mark"), "Is there any?")
        self.assertEqual(en("i like that exclamation mark"), "I like that!")
        self.assertEqual(en("let me do that full stop"), "Let me do that.")
        self.assertEqual(es("quieres este signo de interrogación"), "¿Quieres este?")
        self.assertEqual(es("dame otro cierra exclamación"), "¡Dame otro!")
        self.assertEqual(es("es el mismo signo de interrogación"), "¿Es el mismo?")
        # A one-word command, or one that presses Enter, is still a word after them.
        self.assertEqual(en("that period"), "That period")
        self.assertEqual(en("a trial period"), "A trial period")
        self.assertEqual(en("this new line"), "This new line")
        self.assertEqual(es("este punto"), "Este punto")
        self.assertEqual(es("esta nueva línea"), "Esta nueva línea")
        # 'punto final' after a demonstrative is a noun phrase.
        self.assertEqual(es("en este punto final del proyecto"), "En este punto final del proyecto")
        self.assertEqual(es("en ese punto final"), "En ese punto final")
        self.assertEqual(es("dame este punto y seguido vale"), "Dame este. Vale")
        # And articles still make a word of any command.
        self.assertEqual(en("the question mark"), "The question mark")
        self.assertEqual(en("a full stop"), "A full stop")
        self.assertEqual(es("el punto y coma"), "El punto y coma")

    def test_extra_exceptions(self):
        self.assertEqual(es("hasta cierto punto"), "Hasta cierto punto")
        self.assertEqual(es("el mismo punto"), "El mismo punto")
        self.assertEqual(es("el primer punto"), "El primer punto")
        self.assertEqual(es("es un buen punto"), "Es un buen punto")
        for adjective in ("clave", "débil", "fuerte", "medio", "muerto", "crítico", "álgido"):
            self.assertEqual(es("ese es su punto " + adjective),
                             "Ese es su punto " + adjective)
            self.assertEqual(es("llegamos punto " + adjective), "Llegamos punto " + adjective)
        self.assertEqual(es("ganó por dos puntos"), "Ganó por dos puntos")
        self.assertEqual(es("puso punto final a la guerra"), "Puso punto final a la guerra")

    def test_sentence_endings_stay_commands(self):
        # 'cierto', 'mismo' and 'no' often end a sentence.
        self.assertEqual(es("es cierto punto"), "Es cierto.")
        self.assertEqual(es("lo mismo punto"), "Lo mismo.")
        self.assertEqual(es("te digo que no punto"), "Te digo que no.")
        self.assertEqual(es("la lista dos puntos pan"), "La lista: pan")

    def test_blocked_command_does_not_fall_back_to_a_shorter_one(self):
        self.assertEqual(es("el punto y coma"), "El punto y coma")
        self.assertNotIn(".", es("puso punto final"))

    def test_enter_inside_a_phrase_is_typed_as_words(self):
        self.assertEqual(es("salto de línea y sigo"), "Salto de línea y sigo")
        self.assertEqual(es("esto es punto y aparte para mí"), "Esto es punto y aparte para mí")
        self.assertEqual(en("new line please"), "New line please")
        # Commands after the Enter keep it: nothing but punctuation follows.
        self.assertEqual(es("hola nueva línea abre paréntesis"), "Hola⏎(")

    def test_spoken_enter_off(self):
        self.assertEqual(es("hola nueva línea", enter=False), "Hola nueva línea")
        self.assertEqual(es("hola punto y aparte", enter=False), "Hola punto y aparte")
        self.assertEqual(es("hola punto", enter=False), "Hola.")

    def test_commands_off_types_every_word(self):
        self.assertEqual(es("hola coma qué tal interrogación", commands=False),
                         "Hola coma qué tal interrogación")
        self.assertEqual(text(Formatter("es", commands=False), "borra eso"), "Borra eso")
        self.assertEqual(text(Formatter("en", commands=False), "scratch that"), "Scratch that")


class WholePhraseCommandsTest(unittest.TestCase):
    def test_actions(self):
        cases = {
            "es": {"borra eso": "undo_phrase", "borrar eso": "undo_phrase",
                   "borra palabra": "delete_word", "borrar palabra": "delete_word",
                   "borra letra": "backspace", "borrar letra": "backspace",
                   "deshacer eso": "undo", "terminar dictado": "stop",
                   "parar dictado": "stop", "fin del dictado": "stop"},
            "en": {"scratch that": "undo_phrase", "delete that": "undo_phrase",
                   "delete word": "delete_word", "delete letter": "backspace",
                   "undo that": "undo", "stop dictation": "stop", "stop listening": "stop"},
        }
        for lang, table in cases.items():
            for words, action in table.items():
                self.assertEqual(Formatter(lang).phrase(words), ("action", action), words)
                self.assertIn(action, dictation.ACTIONS)

    def test_case_and_extra_spaces_do_not_matter(self):
        self.assertEqual(Formatter("es").phrase("  Borra   Eso "), ("action", "undo_phrase"))

    def test_only_as_the_whole_phrase(self):
        self.assertEqual(es("hay que borrar eso mañana"), "Hay que borrar eso mañana")
        self.assertEqual(en("please undo that change"), "Please undo that change")

    def test_bare_one_word_forms_are_words(self):
        for words in ("borra", "borrar", "deshacer"):
            self.assertEqual(es(words), words.capitalize())
        for words in ("undo", "backspace"):
            self.assertEqual(en(words), words.capitalize())

    def test_commands_follow_the_dictation_language(self):
        self.assertEqual(en("borra eso"), "Borra eso")
        self.assertEqual(es("scratch that"), "Scratch that")
        self.assertEqual(es("hello period"), "Hello period")

    def test_action_keys(self):
        for action, (kind, count) in dictation.ACTION_KEYS.items():
            self.assertIn(action, dictation.ACTIONS)
            self.assertEqual(len(keymap.edit_reports(kind, count)), 2 * count)


class ConfidenceTest(unittest.TestCase):
    def test_unsure_enter_is_typed_as_words(self):
        f = Formatter("es")
        self.assertEqual(text(f, "hola nueva línea", [1.0, 0.95, 0.5]), "Hola nueva línea")
        f = Formatter("es")
        self.assertEqual(text(f, "hola nueva línea", [1.0, 0.95, 0.9]), "Hola⏎")

    def test_unsure_edit_command_is_typed(self):
        f = Formatter("es")
        self.assertEqual(f.phrase("borra eso", [0.9, 0.4]), ("text", ("Borra eso",)))
        self.assertEqual(Formatter("es").phrase("borra eso", [0.9, 0.9]), ("action", "undo_phrase"))

    def test_stop_needs_no_confidence(self):
        self.assertEqual(Formatter("en").phrase("stop dictation", [0.3, 0.3]), ("action", "stop"))

    def test_punctuation_needs_no_confidence(self):
        f = Formatter("es")
        self.assertEqual(text(f, "hola punto", [0.9, 0.2]), "Hola.")

    def test_unsure_single_word_is_dropped(self):
        f = Formatter("es")
        self.assertEqual(f.phrase("el", [0.3]), ("text", ()))
        self.assertEqual(f.ctx, "start")
        self.assertEqual(text(f, "el", [0.9]), "El")

    def test_without_confidences_every_word_counts(self):
        # Moonshine gives none (conf None): a lone word is typed and a
        # command where it counts always counts (the docs say these rules
        # are Light's only).
        self.assertEqual(text(Formatter("es"), "eh"), "Eh")
        self.assertEqual(text(Formatter("es"), "hola nueva línea"), "Hola⏎")
        self.assertEqual(Formatter("es").phrase("borra eso"), ("action", "undo_phrase"))
        # The same words from Vosk, unsure.
        self.assertEqual(Formatter("es").phrase("eh", [0.4]), ("text", ()))
        self.assertEqual(text(Formatter("es"), "hola nueva línea", [0.95, 0.5, 0.5]),
                         "Hola nueva línea")
        self.assertEqual(Formatter("es").phrase("borra eso", [0.5, 0.5]), ("text", ("Borra eso",)))

    def test_confidences_that_do_not_match_are_ignored(self):
        self.assertEqual(text(Formatter("es"), "hola nueva línea", [0.1]), "Hola⏎")
        self.assertEqual(text(Formatter("es"), "hola nueva línea", ["x", 1, 1]), "Hola⏎")


class SpacingAndCapitalsTest(unittest.TestCase):
    def test_capital_after_marks_alone(self):
        # Moonshine's line may start with a dialogue dash or a spaced quote
        # (voice_worker.plain_text lowers the word after it): the capital
        # goes to the first word with a letter.
        self.assertEqual(es("- qué"), "- Qué")
        self.assertEqual(es("- qué", ctx="stop"), " - Qué")
        self.assertEqual(es("- qué", ctx="word"), " - qué")
        self.assertEqual(es("— hola dijo"), "— Hola dijo")
        self.assertEqual(es("« vale » dijo"), "« Vale » dijo")
        self.assertEqual(en("- hello there"), "- Hello there")
        self.assertEqual(es("- USB listo"), "- USB listo")

    def test_contexts(self):
        self.assertEqual(es("hola", ctx="start"), "Hola")
        self.assertEqual(es("hola", ctx="unknown"), "Hola")
        self.assertEqual(es("hola", ctx="line"), "Hola")
        self.assertEqual(es("hola", ctx="word"), " hola")
        self.assertEqual(es("hola", ctx="stop"), " Hola")
        self.assertEqual(es("hola", ctx="space"), "hola")
        self.assertEqual(es("hola", ctx="open"), "hola")
        self.assertEqual(es("hola", ctx="nonsense"), "Hola")

    def test_later_phrases_get_a_space(self):
        f = Formatter("es")
        self.assertEqual(text(f, "hola"), "Hola")
        self.assertEqual(text(f, "qué tal"), " qué tal")
        self.assertEqual(f.ctx, "word")

    def test_no_space_after_new_line_or_opening_mark(self):
        f = Formatter("es")
        text(f, "hola nueva línea")
        self.assertEqual(text(f, "adiós"), "Adiós")
        f = Formatter("es")
        text(f, "dijo abre comillas")
        self.assertEqual(text(f, "hola"), "hola")

    def test_closing_marks_attach(self):
        f = Formatter("es")
        text(f, "hola")
        self.assertEqual(text(f, "coma qué tal"), ", qué tal")
        self.assertEqual(text(f, "cierra paréntesis"), ")")

    def test_capital_after_sentence_end(self):
        self.assertEqual(es("uno punto dos interrogación tres exclamación cuatro"),
                         "Uno. ¿Dos? ¡Tres! Cuatro")
        self.assertEqual(en("yes period two question mark three"), "Yes. Two? Three")
        self.assertEqual(es("uno coma dos"), "Uno, dos")

    def test_english_i(self):
        self.assertEqual(en("yes i think i'm right and i'll go", ctx="word"),
                         " yes I think I'm right and I'll go")
        self.assertEqual(es("i griega", ctx="word"), " i griega")

    def test_accented_capital(self):
        self.assertEqual(es("ñandú"), "Ñandú")
        self.assertEqual(es("él vino"), "Él vino")

    def test_capital_after_an_opening_quote(self):
        # Moonshine may start a line with a quote, a bracket or a dash: the
        # capital goes on the letter after it.
        self.assertEqual(es('"vale" dijo'), '"Vale" dijo')
        self.assertEqual(es("«vale» dijo", ctx="stop"), " «Vale» dijo")
        self.assertEqual(es("(vale) dijo"), "(Vale) dijo")
        self.assertEqual(es('"vale" dijo', ctx="word"), ' "vale" dijo')     # mid-sentence
        self.assertEqual(es("..."), "...")                               # (no letter at all)

    def test_numbers_stay_words(self):
        self.assertEqual(es("son veintitrés"), "Son veintitrés")

    def test_no_period_at_pauses(self):
        f = Formatter("es")
        self.assertEqual(text(f, "hola"), "Hola")
        self.assertEqual(f.ctx, "word")


class InvertedMarksTest(unittest.TestCase):
    def test_question_in_one_phrase(self):
        self.assertEqual(es("qué tal estás interrogación"), "¿Qué tal estás?")
        self.assertEqual(es("qué bien exclamación"), "¡Qué bien!")

    def test_with_a_space_before(self):
        self.assertEqual(es("qué tal interrogación", ctx="stop"), " ¿Qué tal?")

    def test_after_a_period_in_the_same_phrase(self):
        self.assertEqual(es("hola punto cómo estás interrogación"), "Hola. ¿Cómo estás?")

    def test_not_when_the_sentence_began_earlier(self):
        f = Formatter("es")
        self.assertEqual(text(f, "hola qué tal"), "Hola qué tal")
        self.assertEqual(text(f, "estás interrogación"), " estás?")

    def test_not_twice(self):
        self.assertEqual(es("abre interrogación qué tal interrogación"), "¿Qué tal?")
        self.assertEqual(es("abre exclamación hola exclamación"), "¡Hola!")

    def test_mixed(self):
        self.assertEqual(es("qué bien exclamación en serio interrogación"), "¡Qué bien! ¿En serio?")

    def test_after_a_comma_before_a_question_word(self):
        self.assertEqual(es("hola coma qué tal interrogación"), "Hola, ¿qué tal?")
        self.assertEqual(es("oye coma por qué no interrogación"), "Oye, ¿por qué no?")
        self.assertEqual(es("ana coma cuánto cuesta interrogación"), "Ana, ¿cuánto cuesta?")
        self.assertEqual(es("vale coma qué bien exclamación"), "Vale, ¡qué bien!")
        # Without a question word after the comma the whole sentence is the question.
        self.assertEqual(es("quieres café coma té o agua interrogación"),
                         "¿Quieres café, té o agua?")

    def test_no_period_after_a_question_mark(self):
        self.assertEqual(es("qué tal interrogación punto y aparte"), "¿Qué tal?⏎")
        self.assertEqual(es("ya exclamación punto"), "¡Ya!")
        f = Formatter("es")
        text(f, "qué tal interrogación")
        self.assertEqual(text(f, "punto y aparte"), "⏎")
        self.assertEqual(es("espera interrogación puntos suspensivos"), "¿Espera?...")

    def test_not_in_english(self):
        self.assertEqual(en("how are you question mark"), "How are you?")

    def test_after_a_new_line(self):
        f = Formatter("es", ctx="word")
        self.assertEqual(text(f, "vale nueva línea"), " vale⏎")
        self.assertEqual(text(f, "qué hora es interrogación"), "¿Qué hora es?")


class MeasuredExampleTest(unittest.TestCase):
    def test_measured_utterance(self):
        f = Formatter("es")
        out = text(f, "hola coma esto es una prueba de dictado por voz punto")
        out += text(f, "el teclado escribe en el ordenador lo que yo digo punto")
        self.assertEqual(out, "Hola, esto es una prueba de dictado por voz. "
                              "El teclado escribe en el ordenador lo que yo digo.")

    def test_users_recording_commands(self):
        f = Formatter("es")
        out = text(f, "hola coma qué tal interrogación")
        out += text(f, "muy bien exclamación")
        out += text(f, "nos vemos punto y aparte")
        out += text(f, "adiós punto")
        self.assertEqual(out, "Hola, ¿qué tal? ¡Muy bien! Nos vemos.⏎Adiós.")


class BrandNamesTest(unittest.TestCase):
    # What the recognizers were heard writing for each name (written out
    # here, not read from dictation.NAMES, so a lost form fails).
    FORMS = {
        "Cardputer": ("car putas", "car puta", "carputer", "carpulter", "card puter", "cardputer"),
        "AirKeys": ("aire kiss", "air kiss", "airkis", "air keys", "airkeys", "aire keys"),
        "M5Stack": ("m5 stack", "eme cinco stack"),
    }

    def test_every_form_in_both_languages(self):
        for name, forms in self.FORMS.items():
            for form in forms:
                self.assertEqual(es("tengo un " + form + " nuevo", ctx="word"),
                                 " tengo un " + name + " nuevo", form)
                self.assertEqual(en("my " + form + " works", ctx="word"),
                                 " my " + name + " works", form)
                self.assertEqual(screen_text(form), name, form)

    def test_forms_heard_through_the_worker(self):
        # On the user's recording, through the real worker (emulated):
        # Moonshine wrote 'carputter' and, without the gain, 'carputa';
        # Vosk wrote 'car carpenter' and 'aire kids'.
        for form, name in (("carputter", "Cardputer"), ("carpurter", "Cardputer"),
                           ("carputa", "Cardputer"), ("car carpenter", "Cardputer"),
                           ("aire kids", "AirKeys")):
            self.assertIn(form, dictation.NAMES[name])
            self.assertEqual(es("tengo un " + form + " nuevo", ctx="word"),
                             " tengo un " + name + " nuevo", form)
            self.assertEqual(screen_text(form), name, form)
        self.assertNotIn("puta", screen_text("mi carputa nueva").lower())
        # Moonshine's final line on that recording, and a partial of it.
        self.assertEqual(es("el carpurter funciona con boteclado con airkis", ctx="word"),
                         " el Cardputer funciona con boteclado con AirKeys")
        self.assertEqual(screen_text("el carpurter funciona"), "el Cardputer funciona")
        # Still whole words only.
        self.assertEqual(screen_text("el carpenter"), "el carpenter")
        self.assertEqual(screen_text("los kids del aire"), "los kids del aire")

    def test_the_table_has_at_least_these_forms(self):
        for name, forms in self.FORMS.items():
            self.assertTrue(set(forms) <= set(dictation.NAMES[name]), name)
        for name, forms in dictation.NAMES.items():
            for form in forms + (name,):
                self.assertEqual(screen_text(form), name, form)

    def test_case_does_not_matter(self):
        for said, name in (("CAR PUTAS", "Cardputer"), ("Car Putas", "Cardputer"),
                           ("cAr pUtA", "Cardputer"), ("CardPuter", "Cardputer"),
                           ("Air Keys", "AirKeys"), ("AIRKEYS", "AirKeys"), ("Aire Kiss", "AirKeys"),
                           ("M5 STACK", "M5Stack"), ("Eme Cinco Stack", "M5Stack")):
            self.assertEqual(es("uso " + said, ctx="word"), " uso " + name, said)

    def test_the_name_itself_in_any_case(self):
        # An engine that spells it right may lower its first letter.
        self.assertEqual(es("mi m5stack", ctx="word"), " mi M5Stack")
        self.assertEqual(es("mi M5STACK", ctx="word"), " mi M5Stack")
        self.assertEqual(es("el airKeys va", ctx="word"), " el AirKeys va")
        self.assertEqual(es("un Cardputer", ctx="word"), " un Cardputer")

    def test_start_middle_and_end(self):
        self.assertEqual(es("car putas mola"), "Cardputer mola")
        self.assertEqual(es("me encanta el car putas de m5 stack"),
                         "Me encanta el Cardputer de M5Stack")
        self.assertEqual(es("me gusta air keys"), "Me gusta AirKeys")
        self.assertEqual(en("air keys turns it into a keyboard"), "AirKeys turns it into a keyboard")
        self.assertEqual(en("i love my m5 stack"), "I love my M5Stack")

    def test_a_name_keeps_its_own_capitals(self):
        # Mid-sentence AirKeys keeps its capital K, and its A where a word
        # would be lower-case.
        for ctx, typed in (("start", "AirKeys"), ("word", " AirKeys"), ("stop", " AirKeys"),
                           ("space", "AirKeys")):
            self.assertEqual(es("air keys", ctx=ctx), typed, ctx)
        self.assertEqual(es("eme cinco stack", ctx="space"), "M5Stack")
        self.assertEqual(es("hola punto air kiss va bien"), "Hola. AirKeys va bien")

    def test_with_spoken_commands(self):
        self.assertEqual(es("cardputer punto"), "Cardputer.")
        self.assertEqual(es("car putas punto"), "Cardputer.")
        # A command right after a name is a command ('el punto' would be a word).
        self.assertEqual(es("el cardputer punto"), "El Cardputer.")
        self.assertEqual(es("un car putas punto final"), "Un Cardputer.")
        self.assertEqual(es("hola coma air keys"), "Hola, AirKeys")
        self.assertEqual(es("te gusta el car putas interrogación"), "¿Te gusta el Cardputer?")
        self.assertEqual(es("qué es eme cinco stack interrogación"), "¿Qué es M5Stack?")
        self.assertEqual(es("compré un car puta punto y aparte"), "Compré un Cardputer.⏎")
        self.assertEqual(es("abre comillas air kiss cierra comillas", ctx="word"), ' "AirKeys"')
        self.assertEqual(es("car putas guion zero", ctx="word"), " Cardputer-zero")
        self.assertEqual(en("i use air keys period"), "I use AirKeys.")
        self.assertEqual(en("is it an m5 stack question mark"), "Is it an M5Stack?")
        self.assertEqual(en("my carputer new line"), "My Cardputer⏎")

    def test_with_spoken_commands_off(self):
        self.assertEqual(es("car putas punto", commands=False), "Cardputer punto")
        self.assertEqual(en("air keys period", commands=False), "AirKeys period")

    def test_whole_phrase_commands_still_work(self):
        self.assertEqual(Formatter("es").phrase("borra eso"), ("action", "undo_phrase"))
        self.assertEqual(es("borra cardputer"), "Borra Cardputer")

    def test_punctuation_around(self):
        # An engine that punctuates: the marks around a name stay, any
        # between its words goes.
        self.assertEqual(screen_text("¿car putas?"), "¿Cardputer?")
        self.assertEqual(screen_text('dijo "air keys", vale'), 'dijo "AirKeys", vale')
        self.assertEqual(screen_text("Car, putas."), "Cardputer.")
        self.assertEqual(screen_text("(eme cinco stack)"), "(M5Stack)")
        self.assertEqual(screen_text("carputer..."), "Cardputer...")
        self.assertEqual(es("hola car putas, adiós"), "Hola Cardputer, adiós")
        self.assertEqual(es("uso airkeys."), "Uso AirKeys.")

    def test_english_possessive(self):
        self.assertEqual(en("my cardputer's screen", ctx="word"), " my Cardputer's screen")
        self.assertEqual(en("the air keys's menu", ctx="word"), " the AirKeys's menu")
        self.assertEqual(screen_text("carputer’s"), "Cardputer’s")
        # Only after the whole name: "air's keys" is two words.
        self.assertEqual(screen_text("air's keys"), "air's keys")

    def test_whole_words_only(self):
        for said in ("la carputera", "dos cardputers", "un car rojo", "el aire limpio",
                     "aire acondicionado", "eme cinco", "cinco stack", "m5", "car", "puter",
                     "airkiss", "airkeyses", "m5stacks", "un carro"):
            self.assertEqual(es(said, ctx="word"), " " + said, said)
        for said in ("the air is clean", "my car keys", "open air keyboards", "the stack is full",
                     "air quotes", "card games"):
            self.assertEqual(en(said, ctx="word"), " " + said, said)

    def test_other_words_are_untouched(self):
        self.assertEqual(screen_text("Hola Mundo qué TAL"), "Hola Mundo qué TAL")
        self.assertEqual(es("el teclado escribe lo que digo punto"), "El teclado escribe lo que digo.")

    def test_more_than_one_name(self):
        self.assertEqual(es("air keys en el car putas y el cardputer"),
                         "AirKeys en el Cardputer y el Cardputer")
        self.assertEqual(screen_text("m5 stack m5 stack"), "M5Stack M5Stack")

    def test_confidences_follow_the_names(self):
        # 'car putas' is two words heard: not dropped as a lone unsure word.
        self.assertEqual(Formatter("es").phrase("car putas", [0.3, 0.4]), ("text", ("Cardputer",)))
        self.assertEqual(Formatter("es").phrase("carputer", [0.3]), ("text", ()))
        self.assertEqual(Formatter("es").phrase("carputer", [0.9]), ("text", ("Cardputer",)))
        # The Enter after a name still needs only its own words heard clearly.
        f = Formatter("es")
        self.assertEqual(text(f, "hola car putas nueva línea", [1.0, 0.5, 0.5, 0.95, 0.95]),
                         "Hola Cardputer⏎")
        f = Formatter("es")
        self.assertEqual(text(f, "hola car putas nueva línea", [1.0, 0.9, 0.9, 0.95, 0.5]),
                         "Hola Cardputer nueva línea")

    def test_undo_counts_what_was_typed(self):
        f = Formatter("es")
        kind, pieces = f.phrase("air keys punto")
        _, chars, _ = keymap.type_text(pieces, "es")
        token = f.record(chars)
        f.done(token, 1000.0)
        self.assertEqual(f.undo_phrase(1000.0), (len("AirKeys."), None))

    def test_screen_text_is_never_formatted(self):
        # The words as heard: no commands, capitals or spacing rules.
        self.assertEqual(screen_text("hola coma car putas punto"), "hola coma Cardputer punto")
        self.assertEqual(screen_text("  air   keys  "), "AirKeys")
        self.assertEqual(screen_text("car [unk] putas\n\x1b"), "Cardputer")
        for empty in ("", "   ", None, 42, "[unk]"):
            self.assertEqual(screen_text(empty), "", repr(empty))

    def test_a_growing_partial_never_shows_the_swear_word(self):
        words = "me encanta mi car putas nuevo".split()
        for k in range(1, len(words) + 1):
            self.assertNotIn("puta", screen_text(" ".join(words[:k])).lower(), k)
        for raw in ("car puta", "Car Putas.", "car, putas", "¿car putas?"):
            self.assertNotIn("puta", screen_text(raw).lower(), raw)
            self.assertNotIn("puta", es(raw).lower(), raw)


class CleaningTest(unittest.TestCase):
    def test_control_characters_never_reach_the_typer(self):
        kind, pieces = Formatter("es").phrase("hola\nadiós\r\x00\x1b[2J\tvale\u2028fin")
        self.assertEqual(kind, "text")
        self.assertNotIn(ENTER, pieces)
        joined = as_text(pieces)
        for ch in joined:
            self.assertTrue(ch.isprintable(), repr(ch))
        self.assertEqual(joined, "Hola adiós [2J vale fin")

    def test_unknown_word_markers_are_dropped(self):
        self.assertEqual(es("[unk] hola [unk]"), "Hola")

    def test_empty(self):
        f = Formatter("es")
        self.assertEqual(f.phrase(""), ("text", ()))
        self.assertEqual(f.phrase("   "), ("text", ()))
        self.assertEqual(f.phrase(None), ("text", ()))
        self.assertEqual(f.ctx, "start")

    def test_decomposed_accents(self):
        self.assertEqual(es("que\u0301 tal"), "Qué tal")

    def test_unknown_language(self):
        with self.assertRaises(ValueError) as cm:
            Formatter("fr")
        self.assertNotIn("fr", str(cm.exception))


class ContextTest(unittest.TestCase):
    def test_tails(self):
        cases = {None: "start", "": "start", ENTER: "start", "hola\n": "start",
                 "hola": "word", "42": "word", "hola,": "word", "(hola)": "word",
                 "hola.": "stop", "¿qué?": "stop", "¡ya!": "stop", "espera...": "stop",
                 "hola ": "space", "hola. ": "start", "¿": "space", "(": "space",
                 "dijo \"": "space", "dijo \"hola\"": "word", "a-": "space", 5: "start"}
        for tail, ctx in cases.items():
            self.assertEqual(context(tail), ctx, repr(tail))
            self.assertIn(ctx, dictation.CTX)

    def test_ctx_round_trip(self):
        for name in dictation.CTX:
            self.assertEqual(Formatter("es", ctx=name).ctx, name)

    def test_as_text(self):
        self.assertEqual(as_text(("a", ENTER, "b")), "a\nb")
        self.assertEqual(as_text(("a", ENTER), " / "), "a / ")


class UndoHistoryTest(unittest.TestCase):
    NOW = 1000.0

    def typed(self, f, phrase, now=None, layout="es"):
        kind, pieces = f.phrase(phrase)
        _, chars, _ = keymap.type_text(pieces, layout)
        token = f.record(chars)
        if now is not None:
            f.done(token, now)
        return token, chars

    def test_count_matches_what_was_typed(self):
        f = Formatter("es")
        _, chars = self.typed(f, "qué tal estás interrogación nueva línea", self.NOW)
        # "¿Qué tal estás?" + Enter: the composed é and the Enter count one each.
        self.assertEqual(chars, len("¿Qué tal estás?") + 1)
        self.assertEqual(f.undo_phrase(self.NOW + 1), (chars, None))
        self.assertEqual(f.undo_phrase(self.NOW + 1), (0, "empty"))

    def test_dots_count_one_each(self):
        f = Formatter("es")
        _, chars = self.typed(f, "espera puntos suspensivos", self.NOW)
        self.assertEqual(chars, len("Espera..."))

    def test_us_layout_counts_what_it_typed(self):
        f = Formatter("es")
        _, chars = self.typed(f, "qué tal interrogación", self.NOW, layout="us")
        self.assertEqual(chars, len("Que tal?"))

    def test_undo_restores_the_context(self):
        f = Formatter("es")
        self.typed(f, "hola punto", self.NOW)
        self.typed(f, "adiós", self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW), (len(" Adiós"), None))
        self.assertEqual(f.ctx, "stop")
        self.assertEqual(text(f, "vale"), " Vale")

    def test_two_undos_in_a_row(self):
        f = Formatter("es")
        self.typed(f, "uno", self.NOW)
        self.typed(f, "dos", self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW)[0], 4)
        self.assertEqual(f.undo_phrase(self.NOW)[0], 3)
        self.assertEqual(f.ctx, "start")

    def test_manual_input_clears_it(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        f.note_manual_input("hola.")
        self.assertEqual(f.undo_phrase(self.NOW), (0, "manual"))
        self.assertEqual(f.ctx, "stop")
        self.assertEqual(text(f, "vale"), " Vale")

    def test_manual_input_with_nothing_dictated(self):
        f = Formatter("es")
        f.note_manual_input()
        self.assertEqual(f.undo_phrase(self.NOW), (0, "empty"))

    def test_new_dictation_after_manual_input_can_be_undone(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        f.note_manual_input("x")
        self.typed(f, "adiós", self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW), (len(" adiós"), None))
        self.assertEqual(f.undo_phrase(self.NOW), (0, "empty"))

    def test_only_within_the_session(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        g = Formatter("es", ctx=f.ctx)
        self.assertEqual(g.undo_phrase(self.NOW), (0, "empty"))

    def test_pending_until_done(self):
        f = Formatter("es")
        token, chars = self.typed(f, "hola")
        self.assertEqual(f.undo_phrase(self.NOW), (0, "pending"))
        f.done(token, self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW), (chars, None))

    def test_window(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW + dictation.UNDO_WINDOW + 0.5), (0, "old"))
        self.assertEqual(f.undo_phrase(self.NOW + dictation.UNDO_WINDOW - 0.5), (4, None))

    def test_editing_commands_clear_it(self):
        for words, ctx in (("borra palabra", "space"), ("borra letra", "space"),
                           ("deshacer eso", "start")):
            f = Formatter("es")
            self.typed(f, "hola", self.NOW)
            self.assertEqual(f.phrase(words)[0], "action")
            self.assertEqual(f.undo_phrase(self.NOW), (0, "edited"), words)
            self.assertEqual(f.ctx, ctx, words)

    def test_undo_phrase_and_stop_keep_it(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        self.assertEqual(f.phrase("terminar dictado"), ("action", "stop"))
        self.assertEqual(f.phrase("borra eso"), ("action", "undo_phrase"))
        self.assertEqual(f.undo_phrase(self.NOW), (4, None))

    def test_failed_before_anything_was_typed_restores_the_context(self):
        f = Formatter("es")
        self.typed(f, "hola punto", self.NOW)
        token, _ = self.typed(f, "adiós")
        f.failed(token, 0)
        self.assertEqual(f.ctx, "stop")
        self.assertEqual(f.undo_phrase(self.NOW), (len("Hola."), None))

    def test_failed_part_way_forgets_everything(self):
        f = Formatter("es")
        self.typed(f, "hola punto", self.NOW)
        token, _ = self.typed(f, "adiós")
        f.failed(token, 3)
        self.assertEqual(f.ctx, "start")
        self.assertEqual(f.undo_phrase(self.NOW), (0, "edited"))

    def test_failed_after_a_later_phrase_forgets_everything(self):
        f = Formatter("es")
        first, _ = self.typed(f, "hola")
        self.typed(f, "adiós")
        f.failed(first, 0)
        self.assertEqual(f.undo_phrase(self.NOW), (0, "edited"))

    def test_unknown_tokens_are_ignored(self):
        f = Formatter("es")
        f.done(99, self.NOW)
        f.failed(99, 5)
        self.assertEqual(f.ctx, "start")

    def test_done_after_manual_input_does_not_bring_it_back(self):
        f = Formatter("es")
        token, _ = self.typed(f, "hola")
        f.note_manual_input()
        f.done(token, self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW), (0, "manual"))

    def test_empty_phrase_is_not_in_the_history(self):
        f = Formatter("es")
        self.typed(f, "hola", self.NOW)
        token = f.record(0)
        f.done(token, self.NOW)
        self.assertEqual(f.undo_phrase(self.NOW), (4, None))


class NoTextInErrorsTest(unittest.TestCase):
    SENTINEL = "zanahoriasecreta"

    def test_bad_piece_type(self):
        with self.assertRaises(TypeError) as cm:
            keymap.type_text([self.SENTINEL, 42], "es")
        self.assertNotIn(self.SENTINEL, str(cm.exception))

    def test_bad_edit_kind(self):
        with self.assertRaises(KeyError) as cm:
            keymap.edit_reports("delete_everything")
        self.assertNotIn(self.SENTINEL, str(cm.exception))


if __name__ == "__main__":
    unittest.main()
