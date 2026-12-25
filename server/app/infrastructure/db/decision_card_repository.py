"""决策卡的仓储：封装 SQLite 读写，向应用层返回领域实体。"""
from __future__ import annotations

from app.domain.entities import DecisionCard
from app.infrastructure.db.database import connect, transaction
from app.shared.util import as_json, current_user_id, json_value


class DecisionCardRepository:
    def _from_row(self, row) -> DecisionCard | None:
        if row is None:
            return None
        payload = json_value(row["payload_json"], {})
        return DecisionCard(
            id=row["id"], local_date=row["local_date"], trigger=row["trigger"],
            rule_id=row["rule_id"], status=row["status"],
            action=payload.get("action", ""), title=payload.get("title", ""),
            reason=payload.get("reason", ""), params=payload.get("params", {}),
            alternatives=tuple(payload.get("alternatives", [])),
            evidence=tuple(json_value(row["evidence_json"], [])),
            applied_ref=row["applied_ref"], created_at=row["created_at"],
            decided_at=row["decided_at"],
        )

    def pending_for(self, user_id: str, day: str) -> DecisionCard | None:
        with connect() as db:
            row = db.execute("""SELECT * FROM decision_cards WHERE user_id=? AND local_date=?
                AND status='PENDING' ORDER BY created_at DESC LIMIT 1""", (user_id, day)).fetchone()
        return self._from_row(row)

    def rule_ids_for(self, user_id: str, day: str) -> list[str]:
        with connect() as db:
            rows = db.execute("SELECT rule_id FROM decision_cards WHERE user_id=? AND local_date=?",
                              (user_id, day)).fetchall()
        return [row["rule_id"] for row in rows]

    def delete_pending_for(self, user_id: str, day: str) -> int:
        with transaction() as db:
            cur = db.execute(
                "DELETE FROM decision_cards WHERE user_id=? AND local_date=? AND status='PENDING'",
                (user_id, day),
            )
            return cur.rowcount

    def add(self, card: DecisionCard) -> None:
        with transaction() as db:
            db.execute("""INSERT INTO decision_cards(id,user_id,local_date,trigger,rule_id,status,
                payload_json,evidence_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                       (card.id, current_user_id(), card.local_date, card.trigger, card.rule_id, card.status,
                        as_json(card.payload()), as_json(list(card.evidence)), card.created_at))

    def get(self, user_id: str, card_id: str) -> DecisionCard | None:
        with connect() as db:
            row = db.execute("SELECT * FROM decision_cards WHERE id=? AND user_id=?",
                             (card_id, user_id)).fetchone()
        return self._from_row(row)

    def update(self, card: DecisionCard) -> None:
        with transaction() as db:
            db.execute("UPDATE decision_cards SET status=?, applied_ref=?, decided_at=? WHERE id=?",
                       (card.status, card.applied_ref, card.decided_at, card.id))

    def recipe_id_for(self, source_type: str | None, source_ref_id: str | None) -> str | None:
        """由计划餐的来源反查它对应的菜谱（推荐明细或决策卡载荷）。"""
        if not source_ref_id:
            return None
        with connect() as db:
            if source_type == "recommendation":
                row = db.execute("SELECT candidate_ref_id FROM recommendation_items WHERE id=?",
                                 (source_ref_id,)).fetchone()
                return row["candidate_ref_id"] if row else None
            if source_type == "decision_card":
                row = db.execute("SELECT payload_json FROM decision_cards WHERE id=?",
                                 (source_ref_id,)).fetchone()
                if row:
                    return json_value(row["payload_json"], {}).get("params", {}).get("recipe_id")
        return None
