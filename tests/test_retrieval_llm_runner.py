from evals.compare_retrieval_llm import ask_condition, plain_text_hits


def test_plain_text_comparison_returns_locator_bearing_top_five():
    hits = plain_text_hits("PO-5054 toughened glass received", 5)
    assert 0 < len(hits) <= 5
    assert all(hit["file"] and hit["locator"] for hit in hits)


def test_paired_condition_records_model_usage_without_live_transport():
    calls = []

    def fake_chat(_host, _key, payload):
        calls.append(payload)
        return {"choices": [{"message": {"content": "Rohan Mehta [tables/people.csv, people.csv:row:9]"}}],
                "usage": {"total_tokens": 23}}

    result = ask_condition(fake_chat, "test-model", "Who is the buyer?", "Rohan Mehta; source row 9")
    assert result["answer"].startswith("Rohan Mehta")
    assert result["tokens"] == 23
    assert len(calls) == 1 and calls[0]["model"] == "test-model"
