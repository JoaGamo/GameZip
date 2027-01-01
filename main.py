#!/usr/bin/env python3
"""
Game Processor - Refactored Version
Processes game folders: fixes names via IGDB API, handles RAR extraction, and compresses for storage.
"""

import os
import re
import json
import time
import uuid
import shutil
import logging
import argparse
import datetime
import subprocess
from typing import Optional, Tuple, Dict, List, Any
from dataclasses import dataclass, field
from pathlib import Path

import rarfile
import requests
from dotenv import load_dotenv
from discord_notifier import notify_game_processed


# ========================= Data Classes =========================

class ProcessResult(int):
    """Subclass of int preserving truthiness while carrying metadata."""
    def __new__(cls, value: int, *, game_name: str = "", archive_path: Optional[Path] = None, cover_url: Optional[str] = None,
                summary: Optional[str] = None, genres: Optional[List[str]] = None,
                rating: Optional[int] = None, video_id: Optional[str] = None,
                screenshot_id: Optional[str] = None, release_year: Optional[int] = None):
        obj = int.__new__(cls, value)
        obj.game_name = game_name
        obj.archive_path = archive_path
        obj.cover_url = cover_url
        obj.summary = summary
        obj.genres = genres or []
        obj.rating = rating
        obj.video_id = video_id
        obj.screenshot_id = screenshot_id
        obj.release_year = release_year
        return obj


@dataclass
class Config:
    """Configuration data class"""
    category_name: str
    log_file_location: str
    release_date: int
    multithread: str
    store_folder: str
    igdb_client_id: str
    igdb_client_secret: str
    compression_cmd: str
    password_list: List[str]
    skip_unknown_games: bool
    enable_popularity_filter: bool
    min_igdb_rating_count: int
    compression_level: int
    
    @classmethod
    def from_env(cls) -> 'Config':
        """Load configuration from environment variables"""
        load_dotenv()
        
        # Determine compression command
        from shutil import which
        compression_cmd = "7zz" if which("7z") is None else "7z"
        
        return cls(
            category_name=os.getenv("categoryName", ""),
            log_file_location=os.getenv("logFileLocation", "game_processor.log"),
            release_date=2020,
            multithread=os.getenv("multithread", "on"),
            store_folder=os.getenv("storeFolder", "./compressed/"),
            igdb_client_id=os.getenv("client_id", ""),
            igdb_client_secret=os.getenv("client_secret", ""),
            compression_cmd=compression_cmd,
            password_list=[p.strip() for p in os.getenv("password_list", "").split(",") if p.strip()],
            enable_popularity_filter=os.getenv("ENABLE_POPULARITY_FILTER", "false").lower() == "true",
            min_igdb_rating_count=int(os.getenv("MIN_IGDB_RATING_COUNT", "100")),
            skip_unknown_games=os.getenv("SKIP_UNKNOWN_GAMES", "false").lower() == "true",
            compression_level=int(os.getenv("COMPRESSION_LEVEL", "5"))
        )


@dataclass
class GameInfo:
    """Game information from IGDB"""
    name: str
    release_year: Optional[int] = None
    rating_count: int = 0
    igdb_id: Optional[int] = None
    cover_url: Optional[str] = None
    summary: Optional[str] = None
    genres: List[str] = field(default_factory=list)
    rating: Optional[int] = None
    video_id: Optional[str] = None
    screenshot_id: Optional[str] = None


# ========================= Utilities =========================

class GameNameCleaner:
    """Handles game name cleaning and normalization"""
    
    @staticmethod
    def clean_for_search(name: str) -> str:
        """
        Clean filename for API search
        Removes special characters and content in brackets
        """
        # Remove content in brackets [like this]
        cleaned = re.sub(r'\[.*?\]', '', name)
        # Remove special characters except spaces and basic punctuation
        cleaned = re.sub(r'[^\w\s\-]', ' ', cleaned)
        # Remove multiple spaces and trim
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned
    
    @staticmethod
    def clean_for_filesystem(name: str) -> str:
        """
        Clean name for filesystem compatibility
        Removes characters that might cause issues on Windows/Linux
        """
        # Remove/replace problematic characters
        invalid_chars = '<>:"|?*'
        for char in invalid_chars:
            name = name.replace(char, '')
        # Remove trailing dots and spaces (Windows compatibility)
        name = name.rstrip('. ')
        return name[:255]  # Max filename length


class NameMatcher:
    """Handles fuzzy name matching between search terms and game titles"""
    
    @staticmethod
    def calculate_similarity_score(game_name: str, search_term: str) -> int:
        """
        Calculate similarity score between game name and search term
        Higher score = better match
        """
        game_lower = game_name.lower()
        search_lower = search_term.lower()
        
        # Exact match
        if game_lower == search_lower:
            return 1000
        
        # Remove common words for better matching
        common_words = {'the', 'of', 'and', 'a', 'an', 'in', 'on', 'at', 'to', 'for'}
        game_words = set(game_lower.split()) - common_words
        search_words = set(search_lower.split()) - common_words
        
        # All search words found in game name
        if search_words and search_words.issubset(game_words):
            return 900
        
        # Game name starts with search term
        if game_lower.startswith(search_lower):
            return 800 + int(100 * len(search_lower) / len(game_lower))
        
        # Search term starts with game name
        if search_lower.startswith(game_lower):
            return 700 + int(100 * len(game_lower) / len(search_lower))
        
        # Calculate word overlap
        if game_words and search_words:
            overlap = len(game_words & search_words)
            total = len(game_words | search_words)
            if total > 0:
                return int(600 * overlap / total)
        
        # Substring matching
        if search_lower in game_lower:
            return 400 + int(100 * len(search_lower) / len(game_lower))
        
        if game_lower in search_lower:
            return 300 + int(100 * len(game_lower) / len(search_lower))
        
        return 0


# ========================= IGDB API Client =========================

class IGDBClient:
    """IGDB API client for game information retrieval"""
    
    BASE_URL = "https://api.igdb.com/v4"
    TOKEN_URL = "https://id.twitch.tv/oauth2/token"
    
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.logger = logging.getLogger(__name__)
    
    def _get_access_token(self) -> str:
        """Get or refresh access token"""
        if self.access_token:
            return self.access_token
        
        response = requests.post(
            self.TOKEN_URL,
            params={
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'grant_type': 'client_credentials'
            }
        )
        response.raise_for_status()
        
        self.access_token = response.json()['access_token']
        return self.access_token
    
    def search_game(self, search_name: str) -> List[Dict[str, Any]]:
        """
        Search for games by name
        Returns list of matching games with their information
        """
        headers = {
            'Client-ID': self.client_id,
            'Authorization': f'Bearer {self._get_access_token()}',
            'Accept': 'application/json'
        }
        
        # IGDB query
        query = f'''
            search "{search_name}";
            fields name, first_release_date, total_rating_count, id, cover.image_id;
            where game_modes != null & version_parent = null;
            limit 20;
        '''
        
        try:
            response = requests.post(
                f"{self.BASE_URL}/games",
                headers=headers,
                data=query,
                timeout=10
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            self.logger.error(f"IGDB API error: {e}")
            return []
    
    def find_best_match(self, search_name: str) -> Optional[GameInfo]:
        """
        Find the best matching game for the given search term
        """
        games = self.search_game(search_name)
        
        if not games:
            self.logger.warning(f"No games found for: {search_name}")
            return None
        
        # Score and rank games
        matcher = NameMatcher()
        scored_games = []
        
        for game in games:
            if 'name' not in game:
                continue
            
            score = matcher.calculate_similarity_score(game['name'], search_name)
            
            # Add small bonus for popularity
            rating_count = game.get('total_rating_count', 0)
            score += min(rating_count / 100, 50)  # Max 50 point bonus

            scored_games.append((score, game))

        # Sort by score and get the best match
        scored_games.sort(key=lambda x: x[0], reverse=True)

        if scored_games and scored_games[0][0] > 0:
            best_game = scored_games[0][1]

            # Parse release date
            release_year = None
            if 'first_release_date' in best_game:
                release_year = datetime.datetime.fromtimestamp(
                    best_game['first_release_date']
                ).year

            # Fetch additional data in a single query
            cover_url = None
            summary = None
            genres = []
            rating = None
            video_id = None
            screenshot_id = None

            headers = {
                'Client-ID': self.client_id,
                'Authorization': f'Bearer {self._get_access_token()}',
                'Accept': 'application/json'
            }
            query = f'''
                fields
                    summary,
                    screenshots.image_id,
                    genres.name,
                    aggregated_rating,
                    videos.video_id,
                    cover.image_id
                ;
                where id = {best_game['id']};
            '''
            try:
                response = requests.post(
                    f"{self.BASE_URL}/games",
                    headers=headers,
                    data=query,
                    timeout=10
                )
                response.raise_for_status()
                data = response.json()
                if isinstance(data, list) and data:
                    extra = data[0]
                    summary = extra.get('summary')
                    genres = [g.get('name') for g in (extra.get('genres') or []) if isinstance(g, dict) and g.get('name')]
                    rating_value = extra.get('aggregated_rating')
                    rating = round(rating_value) if rating_value is not None else None
                    videos = extra.get('videos') or []
                    video_id = videos[0].get('video_id') if isinstance(videos, list) and videos and isinstance(videos[0], dict) else None
                    screenshots = extra.get('screenshots') or []
                    screenshot_id = screenshots[0].get('image_id') if isinstance(screenshots, list) and screenshots and isinstance(screenshots[0], dict) else None
                    cover = extra.get('cover')
                    image_id = cover.get('image_id') if isinstance(cover, dict) else None
                    cover_url = f"https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg" if image_id else None
            except requests.RequestException as e:
                self.logger.error(f"IGDB cover fetch error: {e}")

            return GameInfo(
                name=best_game['name'],
                release_year=release_year,
                rating_count=best_game.get('total_rating_count', 0),
                igdb_id=best_game.get('id'),
                cover_url=cover_url,
                summary=summary,
                genres=genres,
                rating=rating,
                video_id=video_id,
                screenshot_id=screenshot_id
            )

        return None

# ========================= RAR Handler =========================

class RARHandler:
    """Handles RAR file detection, extraction, and cleanup"""
    
    def __init__(self, password_list: List[str]):
        self.password_list = password_list
        self.logger = logging.getLogger(__name__)
    
    def find_rar_files(self, folder_path: Path) -> Tuple[Optional[Path], List[Path]]:
        """
        Find main RAR file and all related volumes
        Returns (main_rar_path, list_of_all_parts)
        """
        folder_path = Path(folder_path)
        all_files = list(folder_path.iterdir())
        
        # Group RAR files by base name (case-insensitive)
        groups = {}
        for file_path in all_files:
            name = file_path.name.lower()
            if not (name.endswith('.rar') or re.match(r'.*\.[r-z]\d{2}$', name)):
                continue
            base = re.sub(r'(\.part\d+)?\.(rar|[r-z]\d{2})$', '', name)
            groups.setdefault(base, []).append(file_path)
        
        # Helper predicates
        def is_plain_main(n): return n.endswith('.rar') and not re.search(r'\.part\d+\.(rar|[r-z]\d{2})$', n)
        def part_number(n): m = re.search(r'\.part(\d+)\.(rar|[r-z]\d{2})$', n); return int(m.group(1)) if m else None
        def letter_volume(n): m = re.search(r'\.([r-z])(\d{2})$', n); return (m.group(1), int(m.group(2))) if m else None
        
        # Select the appropriate group
        best_group = None
        for base, files in groups.items():
            names = [f.name.lower() for f in files]
            has_main = any(is_plain_main(n) for n in names)
            parts = [part_number(n) for n in names if part_number(n) is not None]
            # Prefer groups with a plain main .rar; tie-break by lowest base name
            score = (0 if has_main else 1, base)
            if best_group is None or score < best_group[0]:
                best_group = (score, base, files, has_main, min(parts) if parts else None)
        
        if not best_group:
            return None, []
        _, selected_base, selected_files, has_main, min_part = best_group
        
        # Determine main file
        main_candidates = [f for f in selected_files if is_plain_main(f.name.lower())]
        if main_candidates:
            main_rar = main_candidates[0]
        else:
            part_candidates = [(f, part_number(f.name.lower())) for f in selected_files if part_number(f.name.lower()) is not None]
            letter_candidates = [(f, letter_volume(f.name.lower())) for f in selected_files if letter_volume(f.name.lower()) is not None]
            if part_candidates:
                part_candidates.sort(key=lambda x: x[1])
                main_rar = part_candidates[0][0]
            elif letter_candidates:
                # Old-style split without a .rar first volume: .r00 is volume 1.
                # Pick the lowest letter volume, not an arbitrary file.
                assert all(v is not None for _, v in letter_candidates)
                letter_candidates.sort(key=lambda x: (x[1][0], x[1][1]))  # type: ignore[operator]
                main_rar = letter_candidates[0][0]
            else:
                main_rar = selected_files[0]
        
        # Sort all members: main first, then part numbers ascending, then letter volumes
        sorted_files = []
        part_files = [(f, part_number(f.name.lower())) for f in selected_files if f != main_rar and part_number(f.name.lower()) is not None]
        letter_files = [(f, letter_volume(f.name.lower())) for f in selected_files if f != main_rar and letter_volume(f.name.lower()) is not None]
        part_files.sort(key=lambda x: x[1])
        letter_files.sort(key=lambda x: (x[1][0], x[1][1]))
        sorted_list = [main_rar] + [f for f, _ in part_files] + [f for f, _ in letter_files]
        return main_rar, sorted_list

    def try_passwords(self, rar_path: Path) -> Optional[str]:
        """Try to unlock RAR with password list
        Returns successful password or None"""
        for password in self.password_list:
            try:
                with rarfile.RarFile(str(rar_path), 'r') as rf:
                    rf.setpassword(password)
                    # Read first member to verify password actually decrypts data
                    if rf.namelist():
                        data = rf.read(rf.namelist()[0], pwd=password)
                        return password
            except (rarfile.PasswordRequired, rarfile.RarWrongPassword):
                continue
            except rarfile.BadRarFile:
                self.logger.error(f"Corrupted RAR file: {rar_path}")
                raise
        return None

    def extract(self, rar_path: Path, extract_to: Path, password: Optional[str] = None) -> bool:
        """Extract RAR file using unrar command"""
        cmd = ['unrar', 'x', '-y', '-o+']  # Extract with overwrite
        if password:
            cmd.append(f'-p{password}')
        else:
            cmd.append('-p-')  # No password
        cmd.extend([str(rar_path), str(extract_to) + os.sep])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                self.logger.error(f"Extraction failed (code {result.returncode}): {result.stderr}")
                return False
            if extract_to.exists() and any(extract_to.iterdir()):
                return True
            return False
        except subprocess.SubprocessError as e:
            self.logger.error(f"Extraction failed: {e}")
            return False

    def process_rar_archive(self, folder_path: Path) -> Tuple[bool, Optional[Path]]:
        """Process RAR files in folder: extract and cleanup
        Returns (success, extracted_content_path)"""
        main_rar, all_rars = self.find_rar_files(folder_path)
        if not main_rar:
            return False, None
        self.logger.info(f"Found RAR archive: {main_rar.name}")
        temp_dir = folder_path / f"temp_extract_{uuid.uuid4().hex[:8]}"
        temp_dir.mkdir(exist_ok=True)
        try:
            password = None
            try:
                with rarfile.RarFile(str(main_rar), 'r') as rf:
                    if rf.needs_password():
                        password = self.try_passwords(main_rar)
                        if not password:
                            raise ValueError(f"Cannot unlock RAR: {main_rar.name}")
            except rarfile.NeedFirstVolume:
                pass
            if not self.extract(main_rar, temp_dir, password):
                raise ValueError(f"Extraction failed: {main_rar.name}")
            # Move extracted contents to main folder
            for item in temp_dir.iterdir():
                dest = folder_path / item.name
                if dest.exists():
                    if dest.is_dir():
                        shutil.rmtree(dest)
                    else:
                        dest.unlink()
                shutil.move(str(item), str(dest))
            # Clean up RAR files ONLY after successful extraction and move-back
            for rar_file in all_rars:
                try:
                    rar_file.unlink()
                    self.logger.debug(f"Removed: {rar_file.name}")
                except OSError as e:
                    self.logger.warning(f"Cannot remove {rar_file.name}: {e}")
            # Find the main game folder
            dirs = [d for d in folder_path.iterdir() if d.is_dir() and not d.name.startswith('temp_')]
            return True, dirs[0] if len(dirs) == 1 else folder_path
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)


# ========================= Compressor =========================

class GameCompressor:
    """Handles game compression to 7z format"""
    
    def __init__(self, config: Config):
        self.config = config
        self.logger = logging.getLogger(__name__)
    
    def compress(self, source_path: Path, game_info: GameInfo) -> Optional[Path]:
        """
        Compress game folder to 7z archive. Returns archive path on success, None on failure.
        """
        # Prepare output filename
        game_name_clean = GameNameCleaner.clean_for_filesystem(game_info.name)
        year = game_info.release_year or self.config.release_date
        
        output_file = Path(self.config.store_folder) / f"{game_name_clean} ({year}).7z"
        
        # Check if already exists
        if output_file.exists():
            self.logger.warning(f"Archive already exists: {output_file}")
            return None
        
        # Ensure output directory exists
        output_file.parent.mkdir(parents=True, exist_ok=True)
        
        # Build compression command
        cmd = [
            self.config.compression_cmd,
            'a',  # Add to archive
            '-t7z',  # 7z format
            f'-mx={self.config.compression_level}',
            f'-mmt={self.config.multithread}',  # Multi-threading
            str(output_file),
            str(source_path) + '/*'
        ]
        
        self.logger.info(f"Compressing: {source_path.name} -> {output_file.name}")
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.logger.info(f"Successfully compressed: {output_file.name}")
            return output_file
        except subprocess.CalledProcessError as e:
            self.logger.error(f"Compression failed: {e}")
            self.logger.error(f"Output: {e.stderr}")
            
            # Clean up partial file
            if output_file.exists():
                output_file.unlink()
            
            return None


# ========================= Main Processor =========================

class GameProcessor:
    """Main game processing orchestrator"""
    
    def __init__(self, config: Config):
        self.config = config
        self.igdb_client = IGDBClient(config.igdb_client_id, config.igdb_client_secret)
        self.rar_handler = RARHandler(config.password_list)
        self.compressor = GameCompressor(config)
        self.logger = logging.getLogger(__name__)
    
    def _passes_popularity_filter(self, game_info: GameInfo) -> bool:
        """Check if game passes the popularity filter"""
        if not self.config.enable_popularity_filter:
            return True
        return game_info.rating_count >= self.config.min_igdb_rating_count
    
    def identify_game(self, folder_path: Path, override_name: Optional[str] = None) -> Optional[GameInfo]:
        """
        Identify game from folder name using IGDB
        """
        if override_name:
            search_clean = GameNameCleaner.clean_for_search(override_name)
            self.logger.info(
                f"Manual name override: '{override_name}' (searching IGDB for release year)"
            )
            igdb_match = self.igdb_client.find_best_match(search_clean)
            release_year = igdb_match.release_year if igdb_match else None
            return GameInfo(
                name=override_name,
                release_year=release_year,
                rating_count=0
            )
        search_name = folder_path.name
        search_clean = GameNameCleaner.clean_for_search(search_name)
        self.logger.info(f"Searching for: '{search_name}' -> '{search_clean}'")
        
        game_info = self.igdb_client.find_best_match(search_clean)
        if game_info:
            if self._passes_popularity_filter(game_info):
                self.logger.info(
                    f"Found match: {game_info.name} "
                    f"({game_info.release_year or 'Unknown year'}) "
                    f"[{game_info.rating_count} ratings]"
                )
                return game_info
            self.logger.warning(
                f"Game '{game_info.name}' failed popularity filter: "
                f"{game_info.rating_count} ratings "
                f"(minimum: {self.config.min_igdb_rating_count})"
            )
            return None
        if self.config.skip_unknown_games:
            self.logger.warning("Game not found and skip_unknown_games=True")
            return None
        self.logger.warning(f"No IGDB match found. Using raw folder name: {search_name}")
        return GameInfo(
            name=search_name,
            release_year=None,
            rating_count=0
        )
    
    def process(self, folder_path: str, override_name: Optional[str] = None) -> ProcessResult:
        """
        Main processing pipeline. Returns ProcessResult (truthy on success).
        """
        folder_path = Path(folder_path).resolve()
        if not folder_path.exists():
            self.logger.error(f"Path does not exist: {folder_path}")
            return ProcessResult(0)
        
        # Step 1: Identify game
        game_info = self.identify_game(folder_path, override_name)
        if not game_info:
            return ProcessResult(0)
        
        # Step 2: Handle RAR extraction if needed
        extraction_success, content_path = self.rar_handler.process_rar_archive(folder_path)
        
        if extraction_success:
            self.logger.info(f"Extracted RAR archive. Content path: {content_path}")
            compress_path = content_path
        else:
            self.logger.info("No RAR archive found or extraction not needed")
            compress_path = folder_path
        
        # Step 3: Compress
        archive_path = self.compressor.compress(compress_path, game_info)
        if not archive_path:
            return ProcessResult(0, game_name=game_info.name)
        
        # Step 4: Compute size and return ProcessResult
        size_gb = archive_path.stat().st_size / (1024 ** 3)
        self.logger.info(f"Archive size: {size_gb:.2f} GB")
        return ProcessResult(
            1,
            game_name=game_info.name,
            archive_path=archive_path,
            cover_url=game_info.cover_url,
            summary=game_info.summary,
            genres=game_info.genres,
            rating=game_info.rating,
            video_id=game_info.video_id,
            screenshot_id=game_info.screenshot_id,
            release_year=game_info.release_year
        )


# ========================= Main Entry Point =========================

def setup_logging(log_file: str, debug: bool = False):
    """Configure logging"""
    level = logging.DEBUG if debug else logging.INFO
    
    logging.basicConfig(
        level=level,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler()  # Also output to console
        ]
    )


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description="Process game folders: fix names, extract RARs, and compress"
    )
    parser.add_argument("input", help="Path to game folder")
    parser.add_argument("-c", "--category", help="Torrent category filter")
    parser.add_argument("-n", "--name", help="Override game name for search")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--force-compress", action="store_true", help="Bypass popularity filter only")
    
    args = parser.parse_args()
    
    # Load configuration
    config = Config.from_env()
    
    # Setup logging
    setup_logging(config.log_file_location, args.debug)
    logger = logging.getLogger(__name__)
    
    # Check category if specified
    if args.category:
        if args.category != config.category_name:
            logger.error(f"Category mismatch: {args.category} != {config.category_name}")
            return 1
    
    # If force-compress is set, disable popularity filter for this run
    if args.force_compress:
        config.enable_popularity_filter = False
        logger.info("Popularity filter disabled via --force-compress")
    
    # Process the game
    try:
        processor = GameProcessor(config)
        result = processor.process(args.input, args.name)
        
        if result:
            size_gb = result.archive_path.stat().st_size / (1024 ** 3) if result.archive_path else 0.0
            logger.info(f"✓ Processing completed successfully ({size_gb:.2f} GB)")
            webhook_url = os.getenv('DISCORD_WEBHOOK_URL')
            if webhook_url:
                notify_game_processed(webhook_url, result.game_name, size_gb, result)
            return 0
        else:
            logger.error("✗ Processing failed")
            return 1
            
    except KeyboardInterrupt:
        logger.info("Process interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1


if __name__ == "__main__":
    exit(main())
