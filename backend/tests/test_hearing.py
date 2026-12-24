from jarvis.speak import speakable


def test_replies_are_spoken_as_words():
    assert speakable(r"Saved to C:\Users\GOD\Desktop\notes.txt.") == "Saved to notes.txt in Desktop."
    assert speakable("✅ Done 🎉 Settings -> Voice") == "Done Settings to Voice"
    assert speakable("Half: 1/2 of it, at 10:30.") == "Half: 1/2 of it, at 10:30."
