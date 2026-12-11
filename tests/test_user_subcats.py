"""Foydalanuvchiga podkategoriya biriktirish.

Admin foydalanuvchi qo'shayotganda kategoriyaga tegishli podkategoriyalarni
belgilaydi; xodim faqat o'sha podkategoriyalardagi zayavkalarni ko'radi.
Hech narsa belgilanmasa — kategoriyadagi barcha zayavkalar ko'rinadi.
"""
import pytest

from conftest import login
import main
from app import models


@pytest.fixture(autouse=True)
def no_tg(monkeypatch):
    monkeypatch.setattr(main, "send_telegram", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_send_async", lambda *a, **kw: None)


@pytest.fixture
def tech(db, seed):
    """Kategoriya + 2 podkategoriya + har biriga zayavka (+ podkategoriyasizi)."""
    dep = models.Department(name="Техотдел SC")
    db.add(dep)
    db.flush()
    s_el = models.Subcategory(name="Электрика", department_id=dep.id)
    s_pl = models.Subcategory(name="Сантехника", department_id=dep.id)
    db.add_all([s_el, s_pl])
    db.flush()

    def mk(title, sub):
        return models.Request(title=title, department_id=dep.id,
                              subcategory_id=sub.id if sub else None,
                              created_by=seed["branch"].id, branch_id=seed["b1"].id,
                              status=models.Status.new)
    r_el, r_pl, r_none = mk("Искрит розетка SC", s_el), mk("Течёт кран SC", s_pl), \
        mk("Без подкатегории SC", None)
    db.add_all([r_el, r_pl, r_none])
    db.commit()
    data = {"dep": dep, "el": s_el, "pl": s_pl,
            "r_el": r_el, "r_pl": r_pl, "r_none": r_none}
    yield data
    db.rollback()
    for u in db.query(models.User).filter(models.User.email.like("%@sc.uz")).all():
        main._purge_user(db, u)
        db.delete(u)
    for r in db.query(models.Request).filter(models.Request.department_id == dep.id).all():
        db.query(models.Notification).filter(
            models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
        db.delete(r)
    db.delete(db.get(models.Department, dep.id))
    db.commit()


def _create(client, seed, email, dep_id, sub_ids, role="executor"):
    login(client, seed["admin"]).post("/admin/users/create", data={
        "full_name": "Техник", "email": email, "password": "test12345", "role": role,
        "department_id": str(dep_id), "phone": "",
        "subcategory_ids": [str(i) for i in sub_ids]}, follow_redirects=False)


def _user(db, email):
    db.expire_all()
    return db.query(models.User).filter(models.User.email == email).one()


def test_admin_formasida_podkategoriya_punkti(client, seed, tech):
    html = login(client, seed["admin"]).get("/admin").text
    assert "subcatbox" in html and "subcategory_ids" in html
    # kategoriya -> podkategoriyalar xaritasi sahifaga uzatilgan
    assert "Электрика" in html and "Сантехника" in html


def test_faqat_belgilangan_podkategoriya_saqlanadi(client, db, seed, tech):
    other = models.Subcategory(name="Чужая SC", department_id=seed["dep_supply"].id)
    db.add(other)
    db.commit()
    try:
        _create(client, seed, "el@sc.uz", tech["dep"].id, [tech["el"].id, other.id])
        u = _user(db, "el@sc.uz")
        # boshqa kategoriyaning podkategoriyasi tashlab yuboriladi
        assert [s.id for s in u.subcategories] == [tech["el"].id]
    finally:
        db.delete(other)
        db.commit()


def test_xodim_faqat_ozi_podkategoriyasini_koradi(client, db, seed, tech):
    _create(client, seed, "el2@sc.uz", tech["dep"].id, [tech["el"].id])
    u = _user(db, "el2@sc.uz")
    c = login(client, u)
    html = c.get("/requests").text
    assert "Искрит розетка SC" in html
    assert "Течёт кран SC" not in html and "Без подкатегории SC" not in html
    assert c.get(f"/requests/{tech['r_el'].id}", follow_redirects=False).status_code == 200
    for r in (tech["r_pl"], tech["r_none"]):
        resp = c.get(f"/requests/{r.id}", follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["location"] == "/requests"


def test_podkategoriyasiz_xodim_hammasini_koradi(client, db, seed, tech):
    _create(client, seed, "all@sc.uz", tech["dep"].id, [])
    u = _user(db, "all@sc.uz")
    assert u.subcategories == []
    html = login(client, u).get("/requests").text
    for t in ("Искрит розетка SC", "Течёт кран SC", "Без подкатегории SC"):
        assert t in html


def test_tahrirlashda_podkategoriya_ozgaradi(client, db, seed, tech):
    _create(client, seed, "ed@sc.uz", tech["dep"].id, [tech["el"].id])
    u = _user(db, "ed@sc.uz")
    form = {"full_name": "Техник", "email": "ed@sc.uz", "role": "executor",
            "department_id": str(tech["dep"].id), "phone": "", "telegram_chat_id": "",
            "password": ""}
    a = login(client, seed["admin"])
    a.post(f"/admin/users/{u.id}/edit",
           data={**form, "subcategory_ids": [str(tech["pl"].id)]}, follow_redirects=False)
    assert [s.id for s in _user(db, "ed@sc.uz").subcategories] == [tech["pl"].id]
    # hech narsa belgilanmasa — cheklov olib tashlanadi
    a.post(f"/admin/users/{u.id}/edit", data=form, follow_redirects=False)
    assert _user(db, "ed@sc.uz").subcategories == []


def test_bildirishnoma_faqat_ozi_podkategoriyasiga(client, db, seed, tech):
    _create(client, seed, "n_el@sc.uz", tech["dep"].id, [tech["el"].id])
    _create(client, seed, "n_all@sc.uz", tech["dep"].id, [])
    el, al = _user(db, "n_el@sc.uz"), _user(db, "n_all@sc.uz")
    to_pl = {u.id for u in main.category_notify_users(
        db, tech["dep"].id, None, tech["pl"].id, check_subcat=True)}
    to_el = {u.id for u in main.category_notify_users(
        db, tech["dep"].id, None, tech["el"].id, check_subcat=True)}
    assert el.id not in to_pl and al.id in to_pl
    assert el.id in to_el and al.id in to_el


def test_kategoriya_tahrirlanganda_biriktirish_saqlanadi(client, db, seed, tech):
    _create(client, seed, "keep@sc.uz", tech["dep"].id, [tech["el"].id])
    el_id = tech["el"].id
    a = login(client, seed["admin"])
    # tartib o'zgardi + yangi podkategoriya: Электрика id'si o'zgarmasligi kerak
    a.post(f"/admin/categories/{tech['dep'].id}/edit", data={
        "name": "Техотдел SC", "subcategories": "Сантехника\nЭлектрика\nВентиляция"},
        follow_redirects=False)
    db.expire_all()
    assert db.get(models.Subcategory, el_id) is not None
    assert [s.id for s in _user(db, "keep@sc.uz").subcategories] == [el_id]
    assert db.get(models.Request, tech["r_el"].id).subcategory_id == el_id
    # Электрика ro'yxatdan olib tashlansa — bog'lanish ham yo'qoladi
    a.post(f"/admin/categories/{tech['dep'].id}/edit", data={
        "name": "Техотдел SC", "subcategories": "Сантехника"}, follow_redirects=False)
    assert _user(db, "keep@sc.uz").subcategories == []
