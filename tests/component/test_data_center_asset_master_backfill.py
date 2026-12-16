from io import StringIO

import pytest
from django.core.management import call_command

from apps.data_center.infrastructure.asset_master_backfill import AssetMasterBackfillService
from apps.data_center.infrastructure.models import AssetAliasModel, AssetMasterModel
from apps.fund.infrastructure.models import FundHoldingModel
from apps.rotation.infrastructure.models import AssetClassModel
from core.integration.asset_master_sources import build_legacy_asset_master_source


@pytest.mark.django_db
def test_asset_master_backfill_service_uses_legacy_holding_and_creates_alias():
    FundHoldingModel.objects.create(
        fund_code="000001",
        report_date="2026-03-31",
        stock_code="601899.SH",
        stock_name="紫金矿业",
    )

    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    report = service.backfill_codes(["601899.SH"])

    assert report.unresolved_codes == []
    assert AssetMasterModel.objects.filter(code="601899.SH", name="紫金矿业").exists()
    assert AssetAliasModel.objects.filter(
        provider_name="legacy",
        alias_code="601899",
        asset__code="601899.SH",
    ).exists()


@pytest.mark.django_db
def test_asset_master_backfill_service_supports_remote_name_recovery(mocker):
    mocker.patch(
        "apps.data_center.infrastructure.asset_master_backfill.AssetMasterBackfillService._fetch_remote_name",
        return_value="中信特钢",
    )

    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    report = service.backfill_codes(["000708.SZ"], include_remote=True)

    assert report.unresolved_codes == []
    assert AssetMasterModel.objects.filter(code="000708.SZ", name="中信特钢").exists()
    assert AssetAliasModel.objects.filter(
        provider_name="legacy",
        alias_code="000708",
        asset__code="000708.SZ",
    ).exists()


@pytest.mark.django_db
def test_asset_master_backfill_service_prefers_akshare_name_table(mocker):
    mocker.patch(
        "apps.data_center.infrastructure.asset_master_backfill.AssetMasterBackfillService._fetch_akshare_name",
        return_value="中远海能",
    )
    eastmoney = mocker.patch(
        "apps.data_center.infrastructure.asset_master_backfill.AssetMasterBackfillService._fetch_eastmoney_name",
        return_value="",
    )

    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    report = service.backfill_codes(["600026.SH"], include_remote=True)

    assert report.unresolved_codes == []
    assert AssetMasterModel.objects.filter(code="600026.SH", name="中远海能").exists()
    eastmoney.assert_not_called()


@pytest.mark.django_db
def test_asset_master_backfill_service_keeps_shanghai_etf_suffix():
    AssetClassModel.objects.create(
        code="510300",
        name="沪深300ETF",
        category="equity",
        currency="CNY",
        is_active=True,
    )

    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    report = service.backfill_codes(["510300"])

    assert report.unresolved_codes == []
    assert AssetMasterModel.objects.filter(code="510300.SH", name="沪深300ETF").exists()
    assert AssetAliasModel.objects.filter(
        provider_name="legacy",
        alias_code="510300",
        asset__code="510300.SH",
    ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("category", ["commodity", "bond"])
def test_rotation_exposure_cannot_establish_instrument_type(category, mocker):
    AssetClassModel.objects.create(code="159991", name="示例ETF", category=category)
    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    remote = mocker.patch.object(service, "_fetch_remote_name", side_effect=AssertionError)

    report = service.backfill_codes(["159991.SZ", "159991"], include_remote=True)

    assert report.unresolved_codes == ["159991.SZ", "159991"]
    assert not report.touched_codes
    assert not AssetMasterModel.objects.filter(code="159991.SZ").exists()
    assert not AssetAliasModel.objects.filter(alias_code="159991").exists()
    remote.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("original_type", ["etf", "futures"])
def test_backfill_cannot_overwrite_or_certify_existing_disputed_master(original_type):
    master = AssetMasterModel.objects.create(
        code="159991.SZ",
        name="原有ETF",
        asset_type=original_type,
        exchange="SZSE",
        is_active=False,
        extra={"original": True},
    )
    AssetClassModel.objects.create(code="159991", name="策略商品ETF", category="commodity")
    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())

    report = service.backfill_codes(["159991.SZ"])

    assert report.unresolved_codes == ["159991.SZ"]
    assert not report.touched_codes
    master.refresh_from_db()
    assert master.asset_type == original_type
    assert master.extra == {"original": True}
    assert not master.is_active
    assert not master.aliases.exists()


@pytest.mark.django_db
def test_disputed_master_without_local_rows_cannot_trigger_remote_replacement(mocker):
    master = AssetMasterModel.objects.create(
        code="159991.SZ", name="示例ETF", asset_type="futures", exchange="SZSE"
    )
    service = AssetMasterBackfillService()
    remote = mocker.patch.object(service, "_fetch_remote_name", side_effect=AssertionError)
    assert service.backfill_codes(["159991.SZ"], include_remote=True).unresolved_codes == [
        "159991.SZ"
    ]
    master.refresh_from_db()
    assert master.asset_type == "futures"
    remote.assert_not_called()


@pytest.mark.django_db
def test_matching_rotation_cannot_reactivate_existing_etf():
    master = AssetMasterModel.objects.create(
        code="159991.SZ",
        name="原有ETF",
        asset_type="etf",
        exchange="SZSE",
        extra={"original": True},
        is_active=False,
    )
    AssetClassModel.objects.create(code="159991", name="策略ETF", category="equity")
    service = AssetMasterBackfillService(source_provider=build_legacy_asset_master_source())
    report = service.backfill_codes(["159991.SZ"])
    assert not report.touched_codes
    master.refresh_from_db()
    assert not master.is_active
    assert master.extra == {"original": True}
    assert master.name == "原有ETF"


@pytest.mark.django_db
def test_conflicting_legacy_rows_are_quarantined_before_writing_any_alias(mocker):
    source = mocker.Mock()
    source.load_local_rows.return_value = {
        "stock_rows": [{"stock_code": "600001.SH", "name": "示例股票"}],
        "fund_rows": [{"fund_code": "159991", "fund_name": "示例ETF", "fund_type": "商品型"}],
        "holding_rows": [],
        "rotation_rows": [{"code": "159991", "name": "策略分类", "category": "commodity"}],
        "pool_rows": [],
    }
    service = AssetMasterBackfillService(source_provider=source)
    report = service.backfill_codes(["159991.SZ", "600001.SH"])
    assert report.unresolved_codes == ["159991.SZ"]
    assert report.touched_codes == ["600001.SH"]
    assert not AssetMasterModel.objects.filter(code="159991.SZ").exists()
    assert not AssetAliasModel.objects.filter(alias_code="159991").exists()


@pytest.mark.django_db
def test_backfill_asset_master_command_backfills_requested_codes():
    FundHoldingModel.objects.create(
        fund_code="000001",
        report_date="2026-03-31",
        stock_code="601899.SH",
        stock_name="紫金矿业",
    )
    stdout = StringIO()

    call_command("backfill_asset_master", "--codes", "601899.SH", stdout=stdout)

    assert "Asset master backfill completed" in stdout.getvalue()
    assert AssetMasterModel.objects.filter(code="601899.SH", name="紫金矿业").exists()
