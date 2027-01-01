import requests
from typing import Optional, List


def notify_game_processed(webhook_url: str, game_name: str, size_gb: float, game_info) -> None:
    """Send Discord embed after successful game compression.

    Args:
        webhook_url: Full webhook URL from env var.
        game_name: Cleaned game name.
        size_gb: Archive size in GB (float).
        game_info: GameInfo dataclass with metadata.
    """
    # Build description from summary, truncated to ~200 chars
    description = None
    summary = getattr(game_info, 'summary', None) if game_info else None
    if summary:
        # Truncate at ~200 chars, respecting word boundaries
        if len(summary) > 200:
            truncated = summary[:200]
            last_space = truncated.rfind(' ')
            if last_space > 0:
                description = truncated[:last_space] + '...'
            else:
                description = summary[:200] + '...'
        else:
            description = summary

    # Build thumbnail (always cover)
    cover_url = getattr(game_info, 'cover_url', None) if game_info else None
    thumbnail_url = cover_url

    # Build image (first screenshot, fallback to cover)
    image_url = None
    if game_info:
        screenshot_id = getattr(game_info, 'screenshot_id', None)
        if screenshot_id:
            image_url = f"https://images.igdb.com/igdb/image/upload/t_screenshot_med/{screenshot_id}.jpg"
        elif cover_url:
            image_url = cover_url

    # Build genres string (max 3, comma-separated)
    genres_str = None
    genres = getattr(game_info, 'genres', None) if game_info else None
    if genres:
        genres_str = ", ".join(genres[:3])

    # Build rating string
    rating_str = None
    rating = getattr(game_info, 'rating', None) if game_info else None
    if rating is not None:
        rating_str = f"{rating}/100"

    # Build trailer string
    trailer_str = None
    video_id = getattr(game_info, 'video_id', None) if game_info else None
    if video_id:
        trailer_str = f"[Ver tráiler](https://www.youtube.com/watch?v={video_id})"

    # Build fields
    fields = [
        {"name": "Size", "value": f"{size_gb:.2f} GB", "inline": True},
    ]

    # Add optional fields
    if genres_str:
        fields.append({"name": "Genres", "value": genres_str, "inline": True})
    if rating_str:
        fields.append({"name": "Rating", "value": rating_str, "inline": True})
    release_year = getattr(game_info, 'release_year', None) if game_info else None
    if release_year is not None:
        fields.append({"name": "Release", "value": str(release_year), "inline": True})
    if trailer_str:
        fields.append({"name": "Trailer", "value": trailer_str, "inline": False})

    # Build embed
    embed = {
        "title": game_name,
        "description": description,
        "color": 0x00FF00,
        "thumbnail": {"url": thumbnail_url} if thumbnail_url else None,
        "image": {"url": image_url} if image_url else None,
        "fields": [f for f in fields if f["value"]],
        "footer": {"text": "New game added"},
    }

    # Remove keys with None values
    embed = {k: v for k, v in embed.items() if v is not None}

    payload = {"embeds": [embed]}
    try:
        response = requests.post(webhook_url, json=payload, timeout=10)
        response.raise_for_status()
    except Exception as e:
        print(f"Discord notification failed: {e}")