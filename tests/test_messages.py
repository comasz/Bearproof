from bearproof import messages


def test_text_joins_parts_with_full_stops() -> None:
    text = messages.Message("Something broke", "Prices are old", "wait").text()
    assert text == "Something broke. Prices are old. What to do: wait"


def test_data_source_down_mentions_last_good_reading() -> None:
    text = messages.data_source_down("Stooq", "yesterday at 21:00").text()
    assert "Stooq could not be reached." in text
    assert "yesterday at 21:00" in text


def test_missing_key_names_variable_only() -> None:
    text = messages.missing_key("FINNHUB_API_KEY").text()
    assert "FINNHUB_API_KEY" in text and ".env" in text


def test_indicators_missing_counts() -> None:
    assert "12 of 15" in messages.indicators_missing(12, 15).text()


def test_no_jargon_tracebacks() -> None:
    text = messages.data_source_down("FRED").text()
    assert "Traceback" not in text and "Exception" not in text
