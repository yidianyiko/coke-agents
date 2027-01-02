from importlib import import_module
from unittest.mock import create_autospec

import pytest

from dao.mongo import MongoDBBase


@pytest.fixture
def context_search(monkeypatch):
    tool = import_module("agent.tools.context_retrieve_tool")
    mongo = create_autospec(MongoDBBase, instance=True)
    mongo.vector_search.return_value = []
    mongo.find_many.return_value = []
    monkeypatch.setattr(tool, "MongoDBBase", lambda: mongo)
    monkeypatch.setattr(tool, "embedding_by_aliyun", lambda text: [1.0])
    monkeypatch.setattr(tool, "build_reminders_projection", lambda *args: "a reminder")
    return tool.context_retrieve_tool, mongo


def test_keyword_and_vector_search_use_the_same_indexed_scope(context_search):
    retrieve, mongo = context_search

    def find(collection, query, limit):
        assert collection == "embeddings"
        assert limit == 5
        if query == {
            "metadata.type": "chat_history",
            "metadata.cid": "role",
            "metadata.uid": "owner",
            "key": {"$regex": "travel", "$options": "i"},
        }:
            return [{"_id": "past", "key": "travel", "value": "a previous trip"}]
        return []

    mongo.find_many.side_effect = find
    result = retrieve(
        character_setting_query="character settings",
        character_setting_keywords="music",
        user_profile_query="user interests",
        user_profile_keywords="piano",
        character_knowledge_query="learned skills",
        character_knowledge_keywords="chords",
        chat_history_query="last trip",
        chat_history_keywords="travel",
        character_id="role",
        user_id="owner",
    )

    assert result["relevant_history"] == "- a previous trip"
    keyword_calls = [call.kwargs["query"] for call in mongo.find_many.call_args_list]
    vector_calls = [
        call.kwargs["metadata_filters"] for call in mongo.vector_search.call_args_list
    ]
    for memory_type, user, keyword in (
        ("character_global", None, "music"),
        ("character_private", "owner", "music"),
        ("user", "owner", "piano"),
        ("character_knowledge", "owner", "chords"),
    ):
        assert {"type": memory_type, "cid": "role", "uid": user} in vector_calls
        for field in ("key", "value"):
            assert {
                "metadata.type": memory_type,
                "metadata.cid": "role",
                "metadata.uid": user,
                field: {"$in": [keyword]},
            } in keyword_calls
    assert {"type": "chat_history", "cid": "role", "uid": "owner"} in vector_calls
    assert len(keyword_calls) == 9
    assert len(vector_calls) == 9


@pytest.mark.parametrize("character_id,user_id", [("", "owner"), ("role", "")])
def test_private_retrieval_requires_both_role_and_user(
    context_search, character_id, user_id
):
    retrieve, mongo = context_search

    result = retrieve(
        character_setting_query="character settings",
        user_profile_query="user interests",
        character_knowledge_query="learned skills",
        chat_history_query="last trip",
        chat_history_keywords="travel",
        character_id=character_id,
        user_id=user_id,
    )

    mongo.find_many.assert_not_called()
    expected_scopes = [{"type": "character_global", "cid": "role", "uid": None}] * 2
    actual_scopes = [
        call.kwargs["metadata_filters"] for call in mongo.vector_search.call_args_list
    ]
    assert actual_scopes == (expected_scopes if character_id else [])
    assert result["relevant_history"] == ""
    assert result["confirmed_reminders"] == "a reminder"
