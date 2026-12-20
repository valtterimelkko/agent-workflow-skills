"""Offline X client checks. No vault, external HTTP or shell config."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from twitterapi_client import TwitterAPIAuthError, TwitterAPIClient


def ok(data):
    response = Mock(status_code=200)
    response.json.return_value = data
    return response


@patch.dict(os.environ, {"SAAS_X_PROVIDER": "blipbird", "BLIPBIRD_API_KEY": "test"}, clear=True)
class XClientTests(unittest.TestCase):
    def test_timeline_envelope_and_id_lookup(self):
        with TwitterAPIClient() as client:
            client._session.get = Mock(side_effect=[
                ok({"data": {"tweets": [{"id": "7", "text": "sample"}]}}),
                ok({"status": "success", "users": [{"id": "2"}]}),
            ])
            self.assertEqual(client.get_user_last_tweets(username="desk")[0].id, "7")
            self.assertEqual(client.get_user_info(user_id="2")["data"]["id"], "2")
            timeline, profile = client._session.get.call_args_list
            self.assertEqual(timeline.args[0], "https://api.blipbird.com/twitter/user/last_tweets")
            self.assertEqual(profile.kwargs["params"], {"userIds": "2"})
            self.assertFalse(timeline.kwargs["allow_redirects"])
            self.assertEqual(client._session.headers["X-API-Key"], "test")

    def test_search_stops_on_repeated_cursor(self):
        with TwitterAPIClient() as client:
            client._session.get = Mock(side_effect=[
                ok({"tweets": [{"id": i}], "has_next_page": True, "next_cursor": "next"})
                for i in ("1", "2")
            ])
            self.assertEqual([t.id for t in client.search_tweets_paginated("example", limit=50)], ["1", "2"])
            self.assertEqual(client._session.get.call_args.kwargs["params"]["cursor"], "next")

    def test_explicit_choice_and_separate_credentials(self):
        with self.assertRaises(TwitterAPIAuthError):
            TwitterAPIClient(api_key="legacy")
        del os.environ["BLIPBIRD_API_KEY"]
        os.environ["TWITTERAPI_KEY"] = "old"
        with self.assertRaises(TwitterAPIAuthError):
            TwitterAPIClient()
        del os.environ["SAAS_X_PROVIDER"]
        with TwitterAPIClient(api_key="legacy") as client:
            self.assertEqual(client.BASE_URL, "https://api.twitterapi.io")
            self.assertEqual(client._session.headers["X-API-Key"], "legacy")
