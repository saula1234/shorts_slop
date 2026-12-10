"""Build the English commentary from the selected multiverse games."""

from __future__ import annotations

import json
from pathlib import Path

import chess


def write_script(episode: dict, out: Path) -> dict:
    worlds = episode["worlds"]
    final = worlds[-1]["game"]
    count = len(final["reinforcements"])
    arrivals = sum(p["arrival"] is not None for p in final["plies"])
    final_ply = final["plies"][-1]
    sealed = final_ply["shields"] == 0
    script = {
        "title": episode["title"],
        "description": (
            "ENDGAME attacks four chess universes at once. His Rift Jump can cross the entire board, "
            "and his Iron Mask can destroy the piece that checks him. Every world he defeats sends "
            "its survivors to one final Stockfish army."
        ),
        "tags": ["chess", "stockfish", "chess variant", "nerfed chess", "chess multiverse", "endgame"],
        "lines": {},
    }
    say = script["lines"]
    say["cold"] = ["He just erased a king. Watch where the rest of the pieces go."]
    say["intro"] = [
        "Four worlds. Four Stockfish armies. And the same masked king on every board.",
        "ENDGAME is invading all four at once. When a king falls, its world breaks apart. "
        "But any black pieces he leaves alive escape into one last board.",
    ]
    say["parallel:0"] = [
        "He opens a Rift straight into the back rank. He can jump to any safe square, even if a piece is there. "
        "Then he needs two ordinary moves to charge it again.",
    ]
    first_shield = next((i for i, p in enumerate(worlds[0]["game"]["plies"]) if p["attacker"]), None)
    if first_shield is not None:
        attacker = chess.piece_name(worlds[0]["game"]["plies"][first_shield]["attacker"]["type"])
        say[f"parallel:{first_shield}"] = [
            f"Stockfish checks him in Cinder. The Iron Mask absorbs the check and destroys the {attacker}. "
            "He gets two charges per board.",
        ]
    totals = 0
    for i, world in enumerate(worlds[:-1]):
        name = world["name"]
        survivors = len(world["game"]["survivors"])
        totals += survivors
        lines = [
            f"{name} falls first. {survivors} black pieces leave through the portal. "
            "Every piece he leaves behind can fight him again.",
            f"That is Frost gone. Another {survivors} make it out. The Resistance is up to {totals}.",
            f"Neon goes dark. {survivors} more get away. Stockfish now has {totals} pieces waiting across the border.",
            f"Mirror is the last world to fall. {count} survivors have reached the Resistance. "
            "Now they all fight for the same king.",
        ]
        say[f"collapse:{i}"] = [lines[i]]

    neon = worlds[2]["game"]["plies"]
    promoted = next((i for i, p in enumerate(neon) if "=Q" in p["san"]), None)
    if promoted is not None and promoted + 1 < len(neon) and neon[promoted + 1]["captured"] == chess.QUEEN:
        say[f"parallel:{promoted}"] = [
            "Over in Neon, a pawn makes it all the way to the other end. Stockfish has a queen again.",
        ]
        say[f"parallel:{promoted + 1}"] = [
            "For exactly one move. The Rift was already charged.",
        ]

    say["resistance"] = [
        f"Stockfish starts the final battle with a full army and {count} survivors in reserve.",
        "The survivors enter when the board has room. ENDGAME still has the same Rift and both mask charges. "
        "To end this, he has to expose the last black king.",
    ]
    say["final:0"] = ["Same opening as before. He jumps behind the pawn line and takes a rook."]
    first_arrival = next((i for i, p in enumerate(final["plies"]) if p["arrival"]), None)
    if first_arrival is not None:
        fact = final["plies"][first_arrival]["arrival"]
        piece = chess.piece_name(fact["type"])
        say[f"final:{first_arrival}"] = [
            f"The first survivor comes through. A {piece} lands on {fact['square'][0].upper()} {fact['square'][1]}. "
            "Now look at how quickly the holes in Stockfish's defense close.",
        ]
    last_shield = next((i for i, p in enumerate(final["plies"]) if p["attacker"] and not p["shields"]), None)
    if last_shield is not None:
        say[f"final:{last_shield}"] = [
            "That bishop costs him his last mask charge. Any check from here on has to be played out.",
        ]
    escape = next((i for i, p in enumerate(final["plies"])
                   if i > (last_shield or 0) and p["kind"] == "rift" and final["plies"][i - 1]["check"]), None)
    if escape is not None:
        say[f"final:{escape}"] = [
            "The queen checks. ENDGAME escapes through a Rift to the other side of the board. "
            "That buys him time, but it empties the charge again.",
        ]
    if len(final["plies"]) >= 4 and final["plies"][-4]["kind"] == "rift":
        say[f"final:{len(final['plies']) - 4}"] = [
            "He spends another Rift to take a defender. Now Stockfish has two moves before he can jump again.",
        ]
    say[f"final:{len(final['plies']) - 1}"] = [
        "Queen to " + final_ply["uci"][2].upper() + " " + final_ply["uci"][3]
        + ". Checkmate." + (" The Rift is still charging, and the mask is empty." if sealed else ""),
    ]
    say["outro"] = [
        f"ENDGAME destroyed four worlds. But the pieces he left behind stopped him. "
        f"{arrivals} survivors made it onto the final board before Stockfish delivered mate.",
        "Which power should face Stockfish next?",
    ]
    (out / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), "utf-8")
    return script
