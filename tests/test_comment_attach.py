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
