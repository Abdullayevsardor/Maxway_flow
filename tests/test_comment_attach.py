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
def tg(monkeypatch):
    """Telegram'ni ushlaymiz: matnlar va yuborilgan fayllar (fon oqimisiz)."""
    sent = {"text": [], "media": []}
    monkeypatch.setattr(main, "send_telegram",
                        lambda cid, text, **kw: sent["text"].append((cid, text)))
    monkeypatch.setattr(main, "_send_media_async",
                        lambda ids, files, caption="", token="":
                        sent["media"].extend((c, list(files), caption) for c in ids if c))
    return sent


@pytest.fixture
def branch_tg(db, seed):
    """Zayavka bergan filial telegramga ulangan."""
    u = seed["branch"]
    old = u.telegram_chat_id
    u.telegram_chat_id = "777"
    db.commit()
    yield "777"
    u.telegram_chat_id = old
    db.commit()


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
def test_formada_fayl_tugmalari_bor(client, seed, executor, req, who):
    u = executor if who == "executor" else seed[who]
    html = login(client, u).get(f"/requests/{req.id}").text
    assert 'enctype="multipart/form-data"' in html
    assert 'id="cmtPInp"' in html and 'id="cmtFInp"' in html


@pytest.mark.parametrize("who", ["executor", "supply"])
def test_rasm_va_fayl_biriktiriladi(client, db, seed, executor, req, who):
    u = executor if who == "executor" else seed[who]
    resp = login(client, u).post(
        f"/requests/{req.id}/comment",
        data={"text": "Фото щитка и акт"},
        files=[("files", ("shchit.jpg", b"\xff\xd8\xff fake", "image/jpeg")),
               ("files", ("akt.pdf", b"%PDF-1.4 fake", "application/pdf")),
               ("files", ("virus.exe", b"MZ", "application/octet-stream"))],
        follow_redirects=False)
    assert resp.status_code == 302
    atts = _files(req.id, db)
    assert sorted(a.kind for a in atts) == ["file", "image"]
    c = db.query(models.Comment).filter(models.Comment.request_id == req.id).one()
    assert all(a.comment_id == c.id for a in atts)
    assert {a.orig_name for a in atts} == {"shchit.jpg", "akt.pdf"}
    for a in atts:
        assert os.path.exists(a.file_path.lstrip("/"))
    html = client.get(f"/requests/{req.id}").text
    assert "akt.pdf" in html and atts[0].file_path in html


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


def test_izoh_fayllari_zayavka_egasiga_telegramda(client, db, executor, req, tg, branch_tg):
    login(client, executor).post(
        f"/requests/{req.id}/comment", data={"text": "Вот фото"},
        files=[("files", ("f.jpg", b"\xff\xd8 fake", "image/jpeg")),
               ("files", ("v.mp4", b"\x00\x00 fake", "video/mp4"))],
        follow_redirects=False)
    assert any(cid == "777" for cid, _ in tg["text"])
    assert len(tg["media"]) == 1
    cid, files, _cap = tg["media"][0]
    assert cid == "777"
    assert sorted(k for k, _, _ in files) == ["image", "video"]
    for _, path, _ in files:
        assert os.path.exists(path)


def test_reshenie_foto_video_zayavka_egasiga(client, db, executor, req, tg, branch_tg):
    req.assignees.append(executor)
    req.status = models.Status.in_progress
    db.commit()
    resp = login(client, executor).post(
        f"/requests/{req.id}/solution", data={"comment": "Заменили розетку"},
        files=[("photos", ("done.jpg", b"\xff\xd8 fake", "image/jpeg")),
               ("videos", ("done.mp4", b"\x00 fake", "video/mp4"))],
        follow_redirects=False)
    assert resp.status_code == 302
    assert len(tg["media"]) == 1
    cid, files, cap = tg["media"][0]
    assert cid == "777" and "Решение" in cap
    assert [k for k, _, _ in files] == ["image", "video"]
    db.expire_all()
    assert db.get(models.Request, req.id).status == models.Status.done


def test_send_telegram_media_hujjatga_qaytadi(monkeypatch, tmp_path):
    """sendPhoto/sendVideo rad etsa — sendDocument bilan qayta urinadi."""
    import io
    import urllib.error
    f = tmp_path / "x.jpg"
    f.write_bytes(b"123")
    calls = []

    def fake(token, method, field, chat_id, path, filename, caption=""):
        calls.append(method)
        if method == "sendPhoto":
            raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(main, "_tg_upload", fake)
    main.send_telegram_media("1", [("image", str(f), "x.jpg")], token="T")
    assert calls == ["sendPhoto", "sendDocument"]
