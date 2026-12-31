import pytest
from unittest.mock import patch

from discord_notifier import notify_game_processed


class FakeGameInfo:
    def __init__(self, **kwargs):
        self.cover_url = kwargs.get('cover_url')
        self.summary = kwargs.get('summary')
        self.genres = kwargs.get('genres', [])
        self.rating = kwargs.get('rating')
        self.release_year = kwargs.get('release_year')
        self.video_id = kwargs.get('video_id')
        self.screenshot_id = kwargs.get('screenshot_id')


class TestNotifyGameProcessed:
    @patch("discord_notifier.requests.post")
    def test_payload_structure(self, mock_post):
        mock_post.return_value.status_code = 204
        info = FakeGameInfo(
            cover_url="https://images.igdb.com/igdb/image/upload/t_cover_big/abc123.jpg",
            summary="A block sandbox game where players build and explore infinite worlds.",
            genres=["Adventure", "Indie", "Simulation", "Strategy"],
            rating=82,
            release_year=2011,
            video_id="MmB9b5njVbA",
            screenshot_id="shot123",
        )
        notify_game_processed("https://discord.com/api/webhook/test", "Minecraft", 1.50, info)
        args, kwargs = mock_post.call_args
        embed = kwargs["json"]["embeds"][0]
        assert embed["title"] == "Minecraft"
        assert embed["color"] == 0x00FF00
        assert embed["description"] == "A block sandbox game where players build and explore infinite worlds."
        assert embed["thumbnail"]["url"] == "https://images.igdb.com/igdb/image/upload/t_cover_big/abc123.jpg"
        assert embed["image"]["url"] == "https://images.igdb.com/igdb/image/upload/t_screenshot_med/shot123.jpg"
        assert embed["footer"]["text"] == "New game added"
        fields = {f["name"]: f for f in embed["fields"]}
        assert fields["Size"]["value"] == "1.50 GB"
        assert fields["Genres"]["value"] == "Adventure, Indie, Simulation"
        assert fields["Rating"]["value"] == "82/100"
        assert fields["Release"]["value"] == "2011"
        assert fields["Trailer"]["value"] == "[Ver tráiler](https://www.youtube.com/watch?v=MmB9b5njVbA)"
        assert kwargs["timeout"] == 10

    @patch("discord_notifier.requests.post")
    def test_summary_truncation(self, mock_post):
        mock_post.return_value.status_code = 204
        info = FakeGameInfo(summary="word " * 60)
        notify_game_processed("https://discord.com/api/webhook/test", "Minecraft", 1.0, info)
        embed = mock_post.call_args.kwargs["json"]["embeds"][0]
        assert embed["description"].endswith("...")
        assert len(embed["description"]) <= 204

    @patch("discord_notifier.requests.post")
    def test_optional_fields_empty(self, mock_post):
        mock_post.return_value.status_code = 204
        info = FakeGameInfo(cover_url="https://images.igdb.com/igdb/image/upload/t_cover_big/abc.jpg")
        notify_game_processed("https://discord.com/api/webhook/test", "IndieGame", 2.0, info)
        embed = mock_post.call_args.kwargs["json"]["embeds"][0]
        assert "description" not in embed
        assert embed["image"]["url"] == "https://images.igdb.com/igdb/image/upload/t_cover_big/abc.jpg"
        fields = embed["fields"]
        assert len(fields) == 1
        assert fields[0] == {"name": "Size", "value": "2.00 GB", "inline": True}

    @patch("discord_notifier.requests.post")
    def test_no_game_info(self, mock_post):
        mock_post.return_value.status_code = 204
        notify_game_processed("https://discord.com/api/webhook/test", "Game", 1.0, None)
        embed = mock_post.call_args.kwargs["json"]["embeds"][0]
        assert "image" not in embed
        assert "thumbnail" not in embed
        assert len(embed["fields"]) == 1

    @patch("discord_notifier.requests.post")
    def test_error_does_not_raise(self, mock_post):
        mock_post.side_effect = Exception("timeout")
        notify_game_processed("https://discord.com/api/webhook/test", "Minecraft", 1.0, None)

    @patch("discord_notifier.requests.post")
    def test_timeout_exception(self, mock_post):
        mock_post.side_effect = Exception("Connection timed out")
        notify_game_processed("https://discord.com/api/webhook/test", "Game", 1.0, None)
