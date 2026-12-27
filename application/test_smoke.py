import datetime
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from constance import config
from django.contrib.gis.geos import Point
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.utils import timezone
from PIL import Image

from application import forms, models as app_models
from application.bot import bot
from application.templatetags import tags
from data import models as data_models, serializers
from data.gibdd import process as gibdd_process
from data.tools import geocode


def _make_tiny_png(name="cover.png"):
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 120, 200)).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@pytest.fixture
def sample_data(db):
    parent = data_models.Region.objects.create(
        name="Тестовая область",
        slug="test-oblast",
        gibdd_code="99",
        level=1,
        is_active=True,
    )
    region = data_models.Region.objects.create(
        name="Тестовый город",
        slug="test-city",
        gibdd_code="9901",
        level=2,
        parent_region=parent,
        is_active=True,
    )
    severity = data_models.Severity.objects.create(
        level=3, name="Тяжёлый", description="Тяжёлый вред", keywords=["стационар"]
    )
    pcat = data_models.ParticipantCategory.objects.create(
        slug="all", name="Все участники"
    )
    category = data_models.Category.objects.create(name="Столкновение")
    light = data_models.Light.objects.create(name="Светлое время суток")
    weather = data_models.Weather.objects.create(name="Ясно")
    nearby = data_models.Nearby.objects.create(name="Регулируемый перекрёсток")
    rc = data_models.RoadCondition.objects.create(name="Сухое")
    tag = data_models.Tag.objects.create(name="ДТП", code="1", is_filter=True)

    dtp = data_models.DTP.objects.create(
        gibdd_slug="9990001",
        region=region,
        address="ул. Тестовая, 1",
        street="ул. Тестовая",
        point=Point(37.6173, 55.7558, srid=4326),
        datetime=datetime.datetime(2025, 5, 1, 12, 30, tzinfo=datetime.timezone.utc),
        participants=2,
        injured=1,
        dead=0,
        category=category,
        light=light,
        severity=severity,
        data={},
    )
    dtp.weather.add(weather)
    dtp.nearby.add(nearby)
    dtp.road_conditions.add(rc)
    dtp.tags.add(tag)
    dtp.participant_categories.add(pcat)

    vcat = data_models.VehicleCategory.objects.create(name="Легковой")
    vehicle = data_models.Vehicle.objects.create(
        gibdd_slug="v1", brand="Lada", vehicle_model="Vesta", color="Белый", year=2021, category=vcat
    )
    violation = data_models.Violation.objects.create(name="Нарушение скоростного режима")
    p_driver = data_models.Participant.objects.create(
        role="Водитель",
        driving_experience=5,
        health_status="Раненый",
        gender="Мужской",
        dtp=dtp,
        vehicle=vehicle,
        severity=severity,
    )
    p_driver.violations.add(violation)

    data_models.Download.objects.create(
        date=datetime.date(2025, 5, 1),
        region=parent,
        last_update=timezone.now(),
    )

    blog_tag = app_models.BlogTag.objects.create(name="Аналитика")
    post = app_models.BlogPost.objects.create(
        title="Тестовая статья",
        slug="test-post",
        author_name="Тестер",
        abstract="Краткое описание",
        text="<p>Полный текст статьи</p>",
        cover=_make_tiny_png(),
        created_at=timezone.now() - datetime.timedelta(days=1),
    )
    post.tags.add(blog_tag)

    app_models.Page.objects.create(slug="about", title="О проекте", text="<p>О проекте</p>")
    app_models.Page.objects.create(slug="opendata", title="Открытые данные", text="<p>Описание</p>")
    app_models.Page.objects.create(slug="donate", title="Поддержка", text="<p>Спасибо!</p>")
    app_models.OpenData.objects.create(
        region=parent, date=datetime.date(2025, 5, 1), file_size=2 * 1024 * 1024
    )

    return {"parent": parent, "region": region, "dtp": dtp, "post": post, "tag": blog_tag}


@pytest.mark.django_db
def test_django_check_and_no_pending_migrations():
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)


@pytest.mark.django_db
def test_core_pages_return_200(sample_data, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    client = Client()

    dtp_slug = sample_data["dtp"].gibdd_slug
    post_slug = sample_data["post"].slug

    urls = [
        "/",
        "/blog/",
        f"/blog/{post_slug}/",
        "/opendata/",
        "/donate/",
        "/pages/about/",
        f"/dtp/{dtp_slug}/",
        "/accounts/login/",
        "/accounts/signup/",
        "/admin/login/",
        "/robots.txt",
        "/sitemap.xml",
    ]
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}"

    with patch("application.views.geocode", return_value={"lat": 55.7558, "long": 37.6173}):
        resp = client.get(f"/dtp/{dtp_slug}/fix_point/")
        assert resp.status_code == 200


@pytest.mark.django_db
def test_core_api_endpoints(sample_data, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    client = Client()

    dtp_slug = sample_data["dtp"].gibdd_slug
    resp = client.get("/api/filters/")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)

    resp = client.get(
        "/api/dtp/",
        {
            "start_date": "2025-01-01",
            "end_date": "2025-12-31",
            "geo_frame": "37.0 55.0, 38.0 55.0, 38.0 56.0, 37.0 56.0, 37.0 55.0",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["id"] == dtp_slug
    assert data[0]["point"] == {"latitude": 55.7558, "longitude": 37.6173}

    resp = client.get(f"/api/dtp_full/{dtp_slug}")
    assert resp.status_code == 200
    assert resp.json()["id"] == sample_data["dtp"].id

    resp = client.get("/api/stat/", {"start_date": "2025-01-01", "end_date": "2025-12-31"})
    assert resp.status_code == 200
    assert resp.json()["count"] == 1

    resp = client.get("/api/dtp_load/", {"year": "2025", "region_slug": "test-oblast"}, follow=True)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)

    resp = client.get("/api/status/", {"delay_threshold": "10000"})
    assert resp.status_code == 200
    assert "delay" in resp.json()


def test_pymorphy3_and_date_standart():
    assert tags.get_word_after_num("день", 5) == "5 дней"
    assert tags.get_word_after_num("человек", 1) == "1 человек"
    formatted = tags.date_standart("2025-05-01")
    assert "2025" in formatted and formatted != "—"

    text = bot.generate_text(
        {
            "string_date": "1 мая",
            "weekday": "четверг",
            "crashes_deaths": "5",
            "date": datetime.date(2025, 5, 1),
        },
        "today_post",
    )
    assert "5 человек" in text


def test_pillow_make_img_in_memory():
    saved = {}

    def fake_save(self, fp, *args, **kwargs):
        buf = io.BytesIO()
        Image.Image.save.__wrapped__(self, buf, format="PNG") if hasattr(Image.Image.save, "__wrapped__") else None
        saved["size"] = self.size
        saved["mode"] = self.mode

    with patch.object(Image.Image, "save", fake_save):
        bot.make_img(
            {
                "crashes_deaths": "12",
                "string_date": "1 мая",
                "date": datetime.date(2025, 5, 1),
            }
        )
    assert saved["size"] == (1138, 630)


def test_recaptcha_form_validation():
    with patch("django_recaptcha.fields.client.submit") as mock_submit:
        mock_submit.return_value = MagicMock(is_valid=True, error_codes=[])
        form = forms.FixPoint({"g-recaptcha-response": "ok", "lat": "55.75", "long": "37.61"})
        assert form.is_valid()


@pytest.mark.django_db
def test_constance_config():
    assert isinstance(config.DONATE_SUM_TOTAL, int)
    assert isinstance(config.SHOW_LANGUAGE_SWITCHER, bool)


@pytest.mark.django_db
def test_drf_extra_fields_and_serializer_cache(sample_data):
    dtps = data_models.DTP.objects.all()
    out = serializers.DTPSerializer(dtps, many=True).data
    assert len(out) == 1
    assert out[0]["point"] == {"latitude": 55.7558, "longitude": 37.6173}


def test_herepy_v7_response_parsing():
    mock_resp = MagicMock()
    mock_resp.as_dict.return_value = {"items": [{"position": {"lat": 60.1699, "lng": 24.9384}}]}
    with patch("data.tools.geocode.herepy.GeocoderApi") as mock_api:
        mock_api.return_value.free_form.return_value = mock_resp
        result = geocode.geocoder_here(address="Helsinki")
    assert result == {"lat": 60.1699, "long": 24.9384}


def test_telegram_async_send_photo(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAMM_CHANNELS", "@test_channel")

    fake_img = tmp_path / "img.png"
    fake_img.write_bytes(b"\x89PNG\r\n\x1a\n")

    mock_bot = MagicMock()
    mock_bot.__aenter__ = AsyncMock(return_value=mock_bot)
    mock_bot.__aexit__ = AsyncMock(return_value=False)
    mock_bot.send_photo = AsyncMock(return_value=None)

    with patch("application.bot.bot.telegram.Bot", return_value=mock_bot), patch(
        "application.bot.bot.os.path.dirname", return_value=str(tmp_path)
    ):
        bot.send_telegram_post("test caption")

    mock_bot.send_photo.assert_awaited_once()


@pytest.mark.django_db
def test_gibdd_process_main_data_utc_without_pytz():
    dtp = data_models.DTP()
    item = {
        "K_UCH": 2,
        "RAN": 1,
        "POG": 0,
        "date": "01.05.2025",
        "Time": "14:25",
        "DTP_V": "Столкновение",
        "infoDtp": {"osv": "Светлое время суток", "s_dtp": "110"},
    }
    gibdd_process._process_main_data(item, dtp)
    assert dtp.datetime == datetime.datetime(2025, 5, 1, 14, 25, tzinfo=datetime.timezone.utc)
