from pi_data_agent.ontology.models import Concept, Ontology
from pi_data_agent.ontology.search import search_ontology


def test_chinese_search():
    ont = Ontology(concepts=[Concept(name='贷款', description='loan account', synonyms=['loan', '借款'])])
    hits = search_ontology(ont, '借款')
    assert hits and hits[0].name == '贷款'
