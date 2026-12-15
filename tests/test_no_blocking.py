"""Telegram sekin javob bersa ham sahifa kutib qolmasligi kerak.

Izoh, yechim va ijrochi tayinlashda xabar fon oqimida ketadi: POST darhol
qaytadi, xabar esa baribir yetkaziladi."""
import threading
import time

import pytest

from conftest import login
import main
from app import models


SLOW = 2.0


@pytest.fixture
def slow_tg(monkeypatch):
    sent, done = [], threading.Event()

    def fake(chat_id, text, **kw):
        time.sleep(SLOW)
        sent.append(chat_id)
        done.set()
    monkeypatch.setattr(main, "send_telegram", fake)
    return sent, done


@pytest.fixture
def setup(db, seed):
    seed["branch"].telegram_chat_id = "111"
    ex = models.User(full_name="Быстрый", email="fast_ex@t.uz", hashed_password="x",
                     role=models.Role.executor, is_active=True,
                     department_id=seed["dep_supply"].id, telegram_chat_id="222")
    db.add(ex)
    r = models.Request(title="Не тормозить", department_id=seed["dep_supply"].id,
                       created_by=seed["branch"].id, branch_id=seed["b1"].id,
                       status=models.Status.in_progress)
    db.add(r)
    db.commit()
    r.assignees.append(ex)
    db.commit()
    yield r, ex
    seed["branch"].telegram_chat_id = ""
    db.query(models.Notification).filter(
        models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
    db.delete(r)
    db.delete(ex)
    db.commit()


def _timed(fn):
    t = time.time()
    resp = fn()
    return resp, time.time() - t


def test_izoh_kutmaydi(client, slow_tg, setup):
    r, ex = setup
    sent, done = slow_tg
    resp, dt = _timed(lambda: login(client, ex).post(
        f"/requests/{r.id}/comment", data={"text": "готово"}, follow_redirects=False))
    assert resp.status_code == 302 and dt < SLOW / 2
    assert done.wait(SLOW * 3) and "111" in sent


def test_yechim_kutmaydi(client, slow_tg, setup):
    r, ex = setup
    sent, done = slow_tg
    resp, dt = _timed(lambda: login(client, ex).post(
        f"/requests/{r.id}/solution", data={"comment": "исправлено"},
        follow_redirects=False))
    assert resp.status_code == 302 and dt < SLOW / 2
    assert done.wait(SLOW * 3) and "111" in sent


def test_tayinlash_kutmaydi(client, slow_tg, setup, seed):
    r, ex = setup
    sent, done = slow_tg
    resp, dt = _timed(lambda: login(client, seed["supply"]).post(
        f"/requests/{r.id}/assign", data={"assigned_to": str(ex.id)},
        follow_redirects=False))
    assert resp.status_code == 302 and dt < SLOW / 2
    assert done.wait(SLOW * 3) and "222" in sent
