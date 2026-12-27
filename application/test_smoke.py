import asyncio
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
from data.parser.dtp_parser.spiders.dtp_spider import DtpSpider
from data.tools import geocode


def _make_tiny_png(name="cover.png"):
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 120, 200)).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@pytest.fixture
def sample_data(db, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)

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
def test_core_pages_and_localization_output(sample_data):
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

    # Verify dot-decimal coordinates on DTP detail page (Django 5.x USE_L10N removal regression)
    dtp_html = client.get(f"/dtp/{dtp_slug}/").content.decode("utf-8")
    assert "[55.7558 +0.0005, 37.6173]" in dtp_html
    assert "55,7558" not in dtp_html
    assert 'content="og:description"' not in dtp_html

    # Verify donation progress bar uses dot-decimal CSS width
    config.DONATE_SUM_TOTAL = 42500
    config.DONATE_SUM_GOAL = 100000
    donate_html = client.get("/donate/").content.decode("utf-8")
    assert "width: 42.5%;" in donate_html
    assert "42,5%" not in donate_html

    # Verify allauth 65.x pages use site layout and include password inputs
    for auth_url in ("/accounts/login/", "/accounts/signup/"):
        html = client.get(auth_url).content.decode("utf-8")
        assert "navbar-brand" in html, f"{auth_url} missing site navbar"
        assert "bootstrap@4.6.2" in html, f"{auth_url} missing Bootstrap CSS"
        assert 'type="password"' in html, f"{auth_url} missing password input"

    # Verify fix_point handles both valid geocode and geocode=None (no 500)
    with patch("application.views.geocode", return_value={"lat": 55.7558, "long": 37.6173}):
        resp = client.get(f"/dtp/{dtp_slug}/fix_point/")
        assert resp.status_code == 200
        fp_html = resp.content.decode("utf-8")
        assert 'value="55.7558"' in fp_html
        assert "55,7558" not in fp_html

    with patch("application.views.geocode", return_value=None):
        resp = client.get(f"/dtp/{dtp_slug}/fix_point/")
        assert resp.status_code == 200

    # Verify fix_point POST accepts dot-decimal float coordinates
    with patch("django_recaptcha.fields.client.submit") as mock_submit, patch(
        "application.views.geocode", return_value=None
    ):
        mock_submit.return_value = MagicMock(is_valid=True, error_codes=[])
        resp = client.post(
            f"/dtp/{dtp_slug}/fix_point/",
            {"g-recaptcha-response": "ok", "lat": "55.7558", "long": "37.6173"},
        )
        assert resp.status_code == 200
        assert "Спасибо за помощь" in resp.content.decode("utf-8")


@pytest.mark.django_db
def test_core_api_endpoints(sample_data):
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


def test_pymorphy3_and_negative_numbers_and_date_standart():
    assert tags.get_word_after_num("день", 5) == "5 дней"
    assert tags.get_word_after_num("день", 1) == "1 день"
    assert tags.get_word_after_num("день", -1) == "-1 день"
    assert tags.get_word_after_num("день", -362) == "-362 дня"
    assert tags.get_word_after_num("человек", 1) == "1 человек"

    # Verify MorphAnalyzer is cached across calls
    assert tags._get_morph() is tags._get_morph()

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
    orig_save = Image.Image.save
    buf = io.BytesIO()

    def fake_save(self, fp, *args, **kwargs):
        orig_save(self, buf, format="PNG")

    with patch.object(Image.Image, "save", fake_save):
        bot.make_img(
            {
                "crashes_deaths": "12",
                "string_date": "1 мая",
                "date": datetime.date(2025, 5, 1),
            }
        )

    assert buf.tell() > 0
    buf.seek(0)
    rendered = Image.open(buf)
    assert rendered.size == (1138, 630)
    assert rendered.mode == "RGBA"


def test_recaptcha_form_validation():
    with patch("django_recaptcha.fields.client.submit") as mock_submit:
        mock_submit.return_value = MagicMock(is_valid=True, error_codes=[])
        form = forms.FixPoint({"g-recaptcha-response": "ok", "lat": "55.75", "long": "37.61"})
        assert form.is_valid()


@pytest.mark.django_db
def test_custom_signup_form_moderator_check():
    bad = forms.MyCustomSignupForm(
        data={"username": "not_a_moderator", "password1": "Str0ngPass!123", "password2": "Str0ngPass!123"}
    )
    assert not bad.is_valid()

    app_models.Moderator.objects.create(username="mod_user")
    good = forms.MyCustomSignupForm(
        data={"username": "mod_user", "password1": "Str0ngPass!123", "password2": "Str0ngPass!123"}
    )
    assert good.is_valid(), good.errors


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


def test_herepy_v7_response_parsing_and_error_handling():
    mock_resp = MagicMock()
    mock_resp.as_dict.return_value = {"items": [{"position": {"lat": 60.1699, "lng": 24.9384}}]}
    with patch("data.tools.geocode.herepy.GeocoderApi") as mock_api:
        mock_api.return_value.free_form.return_value = mock_resp
        assert geocode.geocoder_here(address="Helsinki") == {"lat": 60.1699, "long": 24.9384}

    with patch("data.tools.geocode.herepy.GeocoderReverseApi") as mock_rev:
        mock_rev.return_value.retrieve_addresses.return_value = mock_resp
        assert geocode.geocoder_here(coords=[60.1699, 24.9384]) == {"lat": 60.1699, "long": 24.9384}

    with patch("data.tools.geocode.herepy.GeocoderReverseApi") as mock_rev:
        mock_rev.return_value.retrieve_addresses.side_effect = RuntimeError("invalid key")
        assert geocode.geocoder_here(coords=[60.1699, 24.9384]) is None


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


@pytest.mark.django_db(transaction=True)
def test_scrapy_2_20_dtp_spider_start_async():
    data_models.Tag.objects.create(code="1", name="Test Tag", is_filter=True)
    spider = DtpSpider(tags="False", area_codes="9901", dates="05.2025", region_code="99")

    async def collect():
        return [req async for req in spider.start()]

    reqs = asyncio.run(collect())
    assert len(reqs) == 1
    assert reqs[0].method == "POST"
    assert reqs[0].meta["tag_code"] == "1"


@pytest.mark.django_db
def test_csrf_trusted_origins_and_proxy_ssl_header(settings):
    settings.DEBUG = False
    settings.CSRF_TRUSTED_ORIGINS = ["https://dtp.example.fi"]
    settings.ALLOWED_HOSTS = ["dtp.example.fi", "testserver"]

    client = Client(enforce_csrf_checks=True)
    # GET sets CSRF cookie over proxied HTTPS
    resp = client.get(
        "/accounts/login/",
        HTTP_HOST="dtp.example.fi",
        HTTP_X_FORWARDED_PROTO="https",
    )
    assert resp.status_code == 200
    assert resp.wsgi_request.is_secure()
    csrftoken = client.cookies["csrftoken"].value

    # POST with matching HTTPS Origin passes CSRF origin check
    post_resp = client.post(
        "/accounts/login/",
        {"login": "nobody", "password": "wrong", "csrfmiddlewaretoken": csrftoken},
        HTTP_HOST="dtp.example.fi",
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN="https://dtp.example.fi",
    )
    assert post_resp.status_code != 403
