import unittest
from songs import fits


class Fits(unittest.TestCase):
    def check(self, expected, name, title, typ="serial", year=2010):
        self.assertEqual(expected, fits(name, {"nazev": title, "typ": typ, "rok": year}), name)

    def test_accepts(self):
        self.check(True, "Mr. Robot Soundtrack (S1-S4)", "Mr. Robot")
        self.check(True, "Slow Horses soundtrack Apple TV+ series, seasons 1 - 6", "Slow Horses")
        self.check(True, "Joker (2019) Soundtrack", "Joker", "film", 2019)

    def test_rejects(self):
        self.check(False, "Lupin III OST", "Lupin")
        self.check(False, "Ted 1-2 Official Movie Soundtrack", "ted")
        self.check(False, "South Park The movie 2000 soundtrack", "South Park")
        self.check(False, "Dune 2 Soundtrack", "Dune", "film", 2021)
        self.check(False, "Joker Season 1 soundtrack", "Joker", "film", 2019)
        self.check(False, "Harry Potter and the Cursed Child soundtrack", "Harry Potter")
        self.check(False, "Mr. Robot", "Mr. Robot")
        self.check(False, "Upgrade playlist", "Upgrade", "film", 2018)


if __name__ == "__main__":
    unittest.main()
