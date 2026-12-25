"""The assistant is called Spideyy (2026-12-25) and still answers to Jarvis."""
import numpy as np
import pytest

from jarvis.app import AFFIRM, STOP
from jarvis.listen import WAKE_START, clean_transcript
from jarvis.llm.offline import fast_talk
from jarvis.speak import speakable
from jarvis.wake_personal import PersonalWake


@pytest.mark.parametrize("text", ["Spidey", "Spideyy, open notepad", "Hey Spidy.", "Hey, spider.", "Hey Jarvis", "Spidie what time is it"])
def test_both_names_wake_him(text):
    assert WAKE_START.match(text)


@pytest.mark.parametrize("text", ["Spider in the kitchen", "That was speedy", "JavaScript is fun", "I spied a bird"])
def test_words_like_his_name_do_not(text):
    assert not WAKE_START.match(text)


def test_the_name_is_understood_around_commands_and_said_well():
    assert clean_transcript("Hey Spidey, open notepad") == "open notepad"
    assert clean_transcript("ஸ்பைடி, நேரம் என்ன") == "நேரம் என்ன"
    assert STOP.match("Spideyy, stop") and AFFIRM.match("spideyy yes")
    assert "Spideyy" in fast_talk("who are you?")
    assert speakable("I'm Spideyy.") == "I'm Spidey."


def test_teaching_the_new_name_keeps_the_old_recordings_apart(tmp_path):
    p = PersonalWake(tmp_path)
    p.add_positive(np.zeros(16000, np.float32), "enroll")
    assert p.word() == "jarvis"
    p.start_over("spidey")
    p.start_over("spidey")  # trying again does not throw away what was just recorded
    assert p.word() == "spidey" and p.positives() == []
    assert len(list(tmp_path.glob("positives-jarvis-*/enroll-*.wav"))) == 1
