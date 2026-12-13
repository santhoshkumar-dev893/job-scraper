from spacy_extractor import SpacySkillExtractor


def test_add_skill_is_matched_right_away():
    m = SpacySkillExtractor(["Python"])
    assert [x.name for x in m.extract("We use Tally ERP")] == []
    assert m.add_skill("Tally ERP") is True
    assert m.add_skill("tally erp") is False  # already known
    assert [x.name for x in m.extract("We use tally erp daily")] == ["Tally ERP"]
