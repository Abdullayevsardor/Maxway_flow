"""Izohga rasm/fayl biriktirish.

Ijrochi va menejer zayavkaga (ijrochi biriktirilmagan, «Новая» holatida ham)
izoh orqali rasm va hujjat biriktira olishi SHART.
"""
import os

import pytest

from conftest import login
import main
from app import models


@pytest.fixture(autouse=True)
def no_tg(monkeypatch):
    monkeypatch.setattr(main, "send_telegram", lambda *a, **kw: None)


@pytest.fixture
def executor(db, seed):
    u = models.User(full_name="Электрик Ж", email="elec_cmt@t.uz", hashed_password="x",
                    role=models.Role.executor, is_active=True,
                    department_id=seed["dep_supply"].id)
    db.add(u)
    db.commit()
    yield u
    db.delete(u)
    db.commit()


@pytest.fixture
def req(db, seed):
    r = models.Request(title="Розетка искрит", description="",
                       department_id=seed["dep_supply"].id,
                       created_by=seed["branch"].id, branch_id=seed["b1"].id,
                       status=models.Status.new)
    db.add(r)
    db.commit()
    yield r
    db.query(models.Notification).filter(
        models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
    for a in db.query(models.Attachment).filter(models.Attachment.request_id == r.id):
        fp = a.file_path.lstrip("/")
        if os.path.exists(fp):
            os.remove(fp)
    db.delete(r)
    db.commit()


def _files(r_id, db):
    db.expire_all()
    return db.query(models.Attachment).filter(
        models.Attachment.request_id == r_id, models.Attachment.stage == "comment").all()


@pytest.mark.parametrize("who", ["executor", "supply"])
def test_formada_faqat_foto_video_tugmalari(client, seed, executor, req, who):
    u = executor if who == "executor" else seed[who]
    html = login(client, u).get(f"/requests/{req.id}").text
    assert 'enctype="multipart/form-data"' in html
    assert 'id="cmtPInp"' in html and 'id="cmtVInp"' in html
    assert 'id="cmtFInp"' not in html and "📎 Файл" not in html


@pytest.mark.parametrize("who", ["executor", "supply"])
def test_faqat_rasm_va_video_biriktiriladi(client, db, seed, executor, req, who):
    u = executor if who == "executor" else seed[who]
    resp = login(client, u).post(
        f"/requests/{req.id}/comment",
        data={"text": "Фото и видео щитка"},
        files=[("files", ("shchit.jpg", b"\xff\xd8\xff fake", "image/jpeg")),
               ("files", ("shchit.mp4", b"fake mp4", "video/mp4")),
               ("files", ("akt.pdf", b"%PDF-1.4 fake", "application/pdf")),
               ("files", ("virus.exe", b"MZ", "application/octet-stream"))],
        follow_redirects=False)
    assert resp.status_code == 302
    atts = _files(req.id, db)
    assert sorted(a.kind for a in atts) == ["image", "video"]
    c = db.query(models.Comment).filter(models.Comment.request_id == req.id).one()
    assert all(a.comment_id == c.id for a in atts)
    assert {a.orig_name for a in atts} == {"shchit.jpg", "shchit.mp4"}
    for a in atts:
        assert os.path.exists(a.file_path.lstrip("/"))
    html = client.get(f"/requests/{req.id}").text
    assert all(a.file_path in html for a in atts) and "akt.pdf" not in html


def test_faqat_fayl_matnsiz(client, db, executor, req):
    resp = login(client, executor).post(
        f"/requests/{req.id}/comment", data={"text": ""},
        files=[("files", ("foto.png", b"\x89PNG fake", "image/png"))],
        follow_redirects=False)
    assert resp.status_code == 302
    assert len(_files(req.id, db)) == 1


def test_bosh_izoh_saqlanmaydi(client, db, executor, req):
    login(client, executor).post(f"/requests/{req.id}/comment", data={"text": "  "},
                                 follow_redirects=False)
    db.expire_all()
    assert db.query(models.Comment).filter(models.Comment.request_id == req.id).count() == 0


def test_izoh_ochirilsa_fayl_ham_ochadi(client, db, seed, executor, req):
    login(client, executor).post(
        f"/requests/{req.id}/comment", data={"text": "x"},
        files=[("files", ("a.jpg", b"\xff\xd8 fake", "image/jpeg"))],
        follow_redirects=False)
    att = _files(req.id, db)[0]
    path = att.file_path.lstrip("/")
    assert os.path.exists(path)
    login(client, seed["admin"]).post(f"/comments/{att.comment_id}/delete",
                                      follow_redirects=False)
    assert _files(req.id, db) == []
    assert not os.path.exists(path)


def test_reshenie_foto_video_saytda_zayavka_egasiga(client, db, seed, executor, req):
    """Ijrochi yuborgan foto/video zayavka bergan filialga SAYTda ko'rinadi
    va unga sayt bildirishnomasi keladi."""
    req.assignees.append(executor)
    req.status = models.Status.in_progress
    db.commit()
    resp = login(client, executor).post(
        f"/requests/{req.id}/solution", data={"comment": "Заменили розетку"},
        files=[("photos", ("done.jpg", b"\xff\xd8 fake", "image/jpeg")),
               ("videos", ("done.mp4", b"\x00 fake", "video/mp4"))],
        follow_redirects=False)
    assert resp.status_code == 302
    db.expire_all()
    atts = db.query(models.Attachment).filter(models.Attachment.request_id == req.id,
                                              models.Attachment.stage == "solution").all()
    assert sorted(a.kind for a in atts) == ["image", "video"]
    # filial (zayavka egasi) sahifani ochadi — rasm ham, video ham bor
    html = login(client, seed["branch"]).get(f"/requests/{req.id}").text
    assert "Решение — как исправлено" in html
    for a in atts:
        assert a.file_path in html
    # sayt bildirishnomasi
    n = db.query(models.Notification).filter(
        models.Notification.user_id == seed["branch"].id,
        models.Notification.link == f"/requests/{req.id}").one()
    assert "фото/видео: 2" in n.text
    api = client.get("/api/notifications").json()
    assert any(x["link"] == f"/requests/{req.id}" for x in
               (api.get("items") if isinstance(api, dict) else api) or [])


def test_izoh_fayli_filialga_saytda_korinadi(client, db, seed, executor, req):
    login(client, executor).post(
        f"/requests/{req.id}/comment", data={"text": "Вот видео"},
        files=[("files", ("v.mp4", b"\x00 fake", "video/mp4"))],
        follow_redirects=False)
    att = _files(req.id, db)[0]
    html = login(client, seed["branch"]).get(f"/requests/{req.id}").text
    assert att.file_path in html and "<video" in html
