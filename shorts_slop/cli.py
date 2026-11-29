from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from shorts_slop.config import Settings
from shorts_slop.highlights import fmt_ts

app = typer.Typer(help="Нарезка стримов/подкастов в YouTube Shorts.", no_args_is_help=True)
console = Console()


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Подробные логи")) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="%H:%M:%S",
        handlers=[RichHandler(console=console, show_path=False, rich_tracebacks=True)],
    )
    for noisy in ("httpx", "httpcore", "openai", "googleapiclient", "faster_whisper", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _pipeline():
    from shorts_slop.pipeline import Pipeline

    return Pipeline(Settings.from_env())


@app.command()
def auth() -> None:
    """Авторизация в YouTube (OAuth в браузере), сохраняет token.json."""
    from shorts_slop.uploader import channel_title, get_credentials

    s = Settings.from_env()
    creds = get_credentials(s, interactive=True, force=True)
    console.print(f"[green]OK[/green], канал: [bold]{channel_title(creds)}[/bold]")
    _print_token_left(s)


def _print_token_left(s: Settings) -> None:
    from datetime import datetime, timedelta

    from shorts_slop.uploader import token_hours_left

    left = token_hours_left(s)
    if left is not None:
        until = (datetime.now() + timedelta(hours=left)).strftime("%d.%m %H:%M")
        color = "red" if left < 30 else "dim"
        console.print(f"[{color}]Токен YouTube действует до ~{until} (режим Testing: 7 дней с входа)[/{color}]")


@app.command()
def find(url: str, max_clips: Optional[int] = typer.Option(None, "--max-clips", "-n"),
         force: bool = typer.Option(False, "--force")) -> None:
    """Только найти моменты (без рендера и загрузки) — для отладки качества."""
    from shorts_slop.pipeline import Skip

    p = _pipeline()
    try:
        a = p.analyze(url, max_clips=max_clips, force=force)
    except Skip as e:
        console.print(f"[yellow]{e}[/yellow]")
        raise typer.Exit(0)
    p.log_cost()
    t = Table(title=f"Моменты: {a['meta'].get('title', '')}")
    for col in ("#", "start", "dur", "score", "rank", "llm", "audio", "heat", "type", "hook / verdict"):
        t.add_column(col)
    for i, c in enumerate(a["candidates"], 1):
        t.add_row(str(i), fmt_ts(c.start), f"{c.duration:.0f}s", f"{c.score:.2f}",
                  "-" if c.rank is None else f"{c.rank:.0f}", f"{c.llm_score:.0f}", f"{c.audio:.2f}",
                  "-" if c.heat is None else f"{c.heat:.2f}", c.category,
                  f"{c.hook[:70]}\n[dim]{c.verdict[:100]}[/dim]" if c.verdict else c.hook[:80])
    console.print(t)


@app.command()
def process(url: str,
            max_clips: Optional[int] = typer.Option(None, "--max-clips", "-n"),
            upload: bool = typer.Option(False, "--upload", help="Сразу загрузить на YouTube"),
            category_id: Optional[str] = typer.Option(None, "--category"),
            force: bool = typer.Option(False, "--force", help="Переобработать уже обработанное видео")) -> None:
    """Полный цикл для одного видео: найти моменты, отрендерить шортсы, (загрузить)."""
    from shorts_slop.pipeline import Skip

    try:
        ids = _pipeline().process(url, max_clips=max_clips, upload=upload, category_id=category_id, force=force)
    except Skip as e:
        console.print(f"[yellow]{e}[/yellow]")
        raise typer.Exit(0)
    console.print(f"[green]Готово, клипов: {len(ids)}[/green]  (`shorts list` — посмотреть)")


@app.command()
def rerender(clip_ids: Optional[list[int]] = typer.Argument(None, help="ID клипов; пусто = все незагруженные")) -> None:
    """Пересобрать видео готовых клипов (новая раскладка/субтитры) без нового анализа и без LLM."""
    ids = _pipeline().rerender(clip_ids or None)
    console.print(f"[green]Пересобрано: {len(ids)}[/green]")


@app.command()
def upload(limit: Optional[int] = typer.Option(None, "--limit", "-n")) -> None:
    """Загрузить на YouTube отрендеренные, но ещё не загруженные клипы."""
    vids = _pipeline().upload_pending(limit)
    console.print(f"Загружено: {len(vids)}")


@app.command("list")
def list_clips(status: Optional[str] = typer.Option(None, "--status", "-s",
                                                     help="candidate|rendered|uploaded|failed")) -> None:
    """Список клипов в базе."""
    p = _pipeline()
    t = Table()
    for col in ("id", "video", "start", "dur", "score", "status", "title", "youtube"):
        t.add_column(col)
    for r in p.db.clips(status=status):
        t.add_row(str(r["id"]), r["video_id"][:24], fmt_ts(r["start"]), f"{r['end'] - r['start']:.0f}s",
                  f"{r['score'] or 0:.2f}", r["status"], (r["title"] or r["hook"] or "")[:60],
                  r["youtube_id"] or (r["error"] or "")[:40])
    console.print(t)


@app.command()
def stats(sort: str = typer.Option("views", "--sort", "-s", help="views | date | likes")) -> None:
    """Просмотры, лайки и статус загруженных шортсов + сводка по стримерам."""
    from shorts_slop.stats import by_streamer, fetch, fetch_analytics, save_snapshot

    p = _pipeline()
    items = fetch(p.s, p.db)
    if not items:
        console.print("Загруженных роликов пока нет")
        return
    analytics_note = fetch_analytics(p.s, items)
    key = {"views": lambda s: s.views, "likes": lambda s: s.likes,
           "date": lambda s: s.published.timestamp() if s.published else 0}.get(sort, lambda s: s.views)
    items.sort(key=key, reverse=True)

    def opt(v, fmt):
        return "-" if v is None else format(v, fmt)

    t = Table(title="Шортсы на канале")
    numeric = ("просм.", "досм.%", "ср.сек", "вовл.", "лайки", "репост", "подп.", "сек")
    for col in ("#", "стример", "статус", *numeric, "название"):
        t.add_column(col, justify="right" if col in numeric else "left")
    for s in items:
        state = s.state + (" [red]18+[/red]" if s.age_restricted else "")
        if s.state == "public":
            state = "[green]public[/green]" + (" [red]18+[/red]" if s.age_restricted else "")
        t.add_row(str(s.clip_id), s.streamer[:16], state, f"{s.views:,}", opt(s.avg_view_pct, ".0f"),
                  opt(s.avg_view_sec, ".0f"), opt(s.engaged, ","), f"{s.likes:,}", opt(s.shares, "d"),
                  opt(s.subs, "d"), f"{s.duration:.0f}", s.title[:40])
    console.print(t)
    console.print("[dim]досм.% — средний процент просмотра ролика (>100% = пересматривают); "
                  "вовл. — вовлечённые просмотры. Показы в ленте Shorts и доля «пролистали» в API нет — "
                  "YouTube Studio → Аналитика → Контент → Shorts[/dim]")
    if analytics_note:
        console.print(f"[yellow]Аналитика: {analytics_note}[/yellow]")

    live = [s for s in items if s.is_live]
    summary = by_streamer(items)
    if summary:
        t2 = Table(title="По стримерам (только вышедшие ролики)")
        for col in ("стример", "роликов", "медиана просм.", "лучший", "всего просм.", "ср. досм.%", "лайки"):
            t2.add_column(col, justify="left" if col == "стример" else "right")
        for r in summary:
            t2.add_row(r["streamer"], str(r["clips"]), f"{r['median']:,}", f"{r['best']:,}",
                       f"{r['total']:,}", opt(r["avg_pct"], ".0f"), f"{r['likes']:,}")
        console.print(t2)
    scheduled = sum(1 for s in items if s.state.startswith("scheduled"))
    restricted = sum(1 for s in items if s.age_restricted)
    console.print(f"Вышло: {len(live)}, ждут публикации: {scheduled}, с ограничением 18+: {restricted}, "
                  f"всего просмотров: {sum(s.views for s in live):,}")
    console.print(f"[dim]Снимок сохранён в {save_snapshot(p.s, items)}[/dim]")
    _print_token_left(p.s)


@app.command()
def auto(sources: Path = typer.Option(Path("sources.yaml"), "--sources"),
         videos: Optional[int] = typer.Option(None, "--videos", "-n", help="Сколько видео обработать за прогон"),
         no_upload: bool = typer.Option(False, "--no-upload", help="Только нарезать, не загружать"),
         dry_run: bool = typer.Option(False, "--dry-run", help="Только показать, что было бы выбрано")) -> None:
    """Полный автомат: выбрать популярные свежие видео из sources.yaml → нарезать → загрузить."""
    if not sources.exists():
        console.print(f"[red]Нет {sources}[/red] — скопируйте sources.example.yaml")
        raise typer.Exit(1)
    p = _pipeline()
    if dry_run:
        from shorts_slop.discovery import discover

        t = Table(title="Кандидаты (в порядке обработки)")
        for col in ("#", "source", "x обычного", "просмотры", "часов назад", "title"):
            t.add_column(col)
        for i, pk in enumerate(discover(p.s, p.db, sources)[:15], 1):
            t.add_row(str(i), pk.source, f"{pk.relative:.2f}", f"{pk.views:,}", f"{pk.age_hours:.0f}", pk.title[:60])
        console.print(t)
        return
    r = p.auto(sources, videos=videos, upload=not no_upload)
    console.print(f"[green]Готово:[/green] видео {r['videos']}, клипов {r['clips']}, загружено {r['uploaded']}")


@app.command()
def watch(sources: Path = typer.Option(Path("sources.yaml"), "--sources"),
          once: bool = typer.Option(False, "--once", help="Один проход (для cron/Планировщика задач)"),
          interval: int = typer.Option(60, "--interval", help="Минут между проходами"),
          upload: bool = typer.Option(False, "--upload")) -> None:
    """Следить за каналами из sources.yaml и обрабатывать новые видео."""
    if not sources.exists():
        console.print(f"[red]Нет {sources}[/red] — скопируйте sources.example.yaml")
        raise typer.Exit(1)
    p = _pipeline()
    while True:
        p.watch_once(sources, upload=upload)
        if once:
            break
        logging.getLogger(__name__).info("Следующий проход через %d мин", interval)
        time.sleep(interval * 60)


if __name__ == "__main__":
    app()
