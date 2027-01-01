import logging
from unittest import mock

import pytest
from zigpy.exceptions import FormationFailure

import zigpy_znp.commands as c
import zigpy_znp.types as t
from zigpy_znp.types.nvids import ExNvIds, OsalNvIds

from ..conftest import (
    ALL_DEVICES,
    FORMED_DEVICES,
    FORMED_ZSTACK3_DEVICES,
    BaseZStack1CC2531,
    FormedLaunchpadCC26X2R1,
    FormedZStack3CC2531,
    FormedZStack3WithModel,
    ResetLaunchpadCC26X2R1,
)


@pytest.mark.parametrize(
    "reported_model, expected_model",
    [
        pytest.param(None, "CC2652", id="unsupported"),
        pytest.param(b"", "CC2652", id="empty"),
        pytest.param(b"CC2674P10", "CC2674P10", id="cc2674p10"),
        pytest.param(b"Caf\xc3\xa9", "Caf\u00e9", id="utf8"),
    ],
)
async def test_load_network_info_model(
    reported_model, expected_model, make_connected_znp
):
    if reported_model is None:
        znp, _ = await make_connected_znp(server_cls=FormedLaunchpadCC26X2R1)
    else:
        znp, znp_server = await make_connected_znp(server_cls=FormedZStack3WithModel)
        znp_server.reported_model = reported_model

    await znp.load_network_info()

    assert znp.node_info.model == expected_model

    await znp.disconnect()


@pytest.mark.parametrize("to_device", ALL_DEVICES)
@pytest.mark.parametrize("from_device", FORMED_DEVICES)
async def test_state_transfer(from_device, to_device, make_connected_znp):
    formed_znp, _ = await make_connected_znp(server_cls=from_device)

    await formed_znp.load_network_info()
    await formed_znp.disconnect()

    empty_znp, _ = await make_connected_znp(server_cls=to_device)

    await empty_znp.write_network_info(
        network_info=formed_znp.network_info,
        node_info=formed_znp.node_info,
    )
    await empty_znp.load_network_info()

    # Z-Stack 1 devices can't have some security info read out
    if issubclass(from_device, BaseZStack1CC2531):
        assert formed_znp.network_info == empty_znp.network_info.replace(
            stack_specific={},
            metadata=formed_znp.network_info.metadata,
        )
    elif issubclass(to_device, BaseZStack1CC2531):
        assert (
            formed_znp.network_info.replace(
                stack_specific={},
                metadata=empty_znp.network_info.metadata,
            )
            == empty_znp.network_info
        )
    else:
        assert formed_znp.network_info == empty_znp.network_info.replace(
            metadata=formed_znp.network_info.metadata
        )

    assert formed_znp.node_info == empty_znp.node_info.replace(
        version=formed_znp.node_info.version,
        model=formed_znp.node_info.model,
        manufacturer=formed_znp.node_info.manufacturer,
    )


@pytest.mark.parametrize("device", [FormedZStack3CC2531])
async def test_broken_cc2531_load_state(device, make_connected_znp, caplog):
    znp, znp_server = await make_connected_znp(server_cls=device)

    # "Bad" TCLK seed is a TCLK from Z-Stack 1 with the first 16 bytes overwritten
    znp_server._nvram[ExNvIds.LEGACY][OsalNvIds.TCLK_SEED] += (
        b"liance092\x00\x00\x00\x00\x00\x00\x00"
    )

    caplog.set_level(logging.ERROR)
    await znp.load_network_info()
    assert "inconsistent" in caplog.text

    await znp.disconnect()


@pytest.mark.parametrize("device", [FormedZStack3CC2531])
async def test_state_write_tclk_zstack3(device, make_connected_znp, caplog):
    formed_znp, _ = await make_connected_znp(server_cls=device)

    await formed_znp.load_network_info()
    await formed_znp.disconnect()

    empty_znp, _ = await make_connected_znp(server_cls=device)

    caplog.set_level(logging.WARNING)
    await empty_znp.write_network_info(
        network_info=formed_znp.network_info.replace(
            tc_link_key=formed_znp.network_info.tc_link_key.replace(
                # Non-standard TCLK
                key=t.KeyData.convert("AA:BB:CC:DD:AA:BB:CC:DD:AA:BB:CC:DD:AA:BB:CC:DD")
            )
        ),
        node_info=formed_znp.node_info,
    )
    assert "TC link key is configured at build time in Z-Stack 3" in caplog.text

    await empty_znp.load_network_info()

    # TCLK was not changed
    assert formed_znp.network_info == empty_znp.network_info


@pytest.mark.parametrize("device", ALL_DEVICES)
async def test_write_settings_fast(device, make_connected_znp):
    formed_znp, _ = await make_connected_znp(server_cls=FormedLaunchpadCC26X2R1)
    await formed_znp.load_network_info()
    await formed_znp.disconnect()

    znp, _ = await make_connected_znp(server_cls=device)

    formed_znp.network_info.stack_specific["form_quickly"] = True

    with mock.patch("zigpy_znp.znp.security.write_devices") as mock_write_devices:
        await znp.write_network_info(
            network_info=formed_znp.network_info,
            node_info=formed_znp.node_info,
        )

    # We don't waste time writing device info
    assert len(mock_write_devices.mock_awaits) == 0


@pytest.mark.parametrize(
    "extra_users",
    [
        t.AddrMgrUserType.Default,
        t.AddrMgrUserType.Assoc | t.AddrMgrUserType.Security,
    ],
)
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_load_devices_binding_user_bit(device, extra_users, make_connected_znp):
    """Address manager entries are a bitmap of users: a device that is also the
    destination of one of the coordinator's bindings still has to be read out."""

    from zigpy_znp.znp import security

    znp, _ = await make_connected_znp(server_cls=device)
    entries = await security.read_addr_manager_entries(znp)

    def with_users(users):
        return [
            entry.replace(type=entry.type | users)
            if entry.type & (t.AddrMgrUserType.Assoc | t.AddrMgrUserType.Security)
            else entry
            for entry in entries
        ]

    without_binding = with_users(extra_users)
    await security.write_addr_manager_entries(znp, without_binding)
    await znp.load_network_info(load_devices=True)
    expected = znp.network_info

    # Every device is read out, so none can be missing from both results
    unused = (t.EUI64.convert("00" * 8), t.EUI64.convert("FF" * 8))
    devices = [e for e in without_binding if e.extAddr not in unused]
    children = [e.extAddr for e in devices if e.type & t.AddrMgrUserType.Assoc]
    assert children
    assert expected.children == children
    assert expected.nwk_addresses == {e.extAddr: e.nwkAddr for e in devices}

    with_binding = with_users(extra_users | t.AddrMgrUserType.Binding)
    assert with_binding != without_binding
    await security.write_addr_manager_entries(znp, with_binding)

    await znp.load_network_info(load_devices=True)
    assert znp.network_info == expected

    await znp.disconnect()


@pytest.mark.parametrize(
    "attributes, has_key",
    [
        (t.KeyAttributes.VERIFIED_KEY, True),
        (t.KeyAttributes.UNVERIFIED_KEY, False),
        (t.KeyAttributes.PROVISIONAL_KEY, False),
        (t.KeyAttributes.DEFAULT_KEY, False),
    ],
)
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_load_devices_link_key_attributes(
    device, attributes, has_key, make_connected_znp
):
    """Z-Stack creates a TCLK table entry for every device that joins, but only uses the
    key derived from the seed once the device has verified it."""

    from zigpy_znp.znp import security

    znp, _ = await make_connected_znp(server_cls=device)
    child = next(
        entry
        for entry in await security.read_addr_manager_entries(znp)
        if entry.type & t.AddrMgrUserType.Assoc
    )

    entry = t.TCLKDevEntry(
        txFrmCntr=12,
        rxFrmCntr=34,
        extAddr=child.extAddr,
        keyAttributes=attributes,
        keyType=t.KeyType.NONE,
        SeedShift_IcIndex=5,
    )

    if znp.version >= 3.30:
        await znp.nvram.write(item_id=ExNvIds.TCLK_TABLE, sub_id=0, value=entry)
    else:
        await znp.nvram.osal_write(OsalNvIds.LEGACY_TCLK_TABLE_START, entry)

    await znp.load_network_info(load_devices=True)

    # The device itself is read out either way
    assert child.extAddr in znp.network_info.children
    assert znp.network_info.nwk_addresses[child.extAddr] == child.nwkAddr

    keys = [k for k in znp.network_info.key_table if k.partner_ieee == child.extAddr]

    if has_key:
        assert [(k.tx_counter, k.rx_counter) for k in keys] == [(12, 34)]
    else:
        assert not keys

    await znp.disconnect()


@pytest.mark.parametrize("device", FORMED_DEVICES)
async def test_formation_failure_on_corrupted_nvram(device, make_connected_znp):
    formed_znp, _ = await make_connected_znp(server_cls=FormedLaunchpadCC26X2R1)
    await formed_znp.load_network_info()
    await formed_znp.disconnect()

    znp, znp_server = await make_connected_znp(server_cls=device)

    # Instead of accepting the write, fail
    write_reset_rsp = znp_server.reply_once_to(
        request=c.SYS.OSALNVWriteExt.Req(
            Id=OsalNvIds.STARTUP_OPTION,
            Offset=0,
            Value=t.ShortBytes(
                (t.StartupOptions.ClearState | t.StartupOptions.ClearConfig).serialize()
            ),
        ),
        responses=[c.SYS.OSALNVWriteExt.Rsp(Status=t.Status.NV_OPER_FAILED)],
        override=True,
    )

    with pytest.raises(FormationFailure):
        await znp.write_network_info(
            network_info=formed_znp.network_info,
            node_info=formed_znp.node_info,
        )

    await write_reset_rsp


async def test_write_network_info_keys(make_connected_znp):
    formed_znp, _ = await make_connected_znp(server_cls=FormedLaunchpadCC26X2R1)
    await formed_znp.load_network_info(load_devices=True)
    await formed_znp.disconnect()

    znp, znp_server = await make_connected_znp(server_cls=ResetLaunchpadCC26X2R1)
    await znp.write_network_info(
        network_info=formed_znp.network_info, node_info=formed_znp.node_info
    )

    # Both network key slots contain the current key
    key = formed_znp.network_info.network_key
    nvram = znp_server._nvram[ExNvIds.LEGACY]

    for nvid in (OsalNvIds.NWK_ACTIVE_KEY_INFO, OsalNvIds.NWK_ALTERN_KEY_INFO):
        assert nvram[nvid] == bytes([key.seq]) + key.key.serialize()

    # Link keys are restored as already verified by the device
    entries = [
        t.TCLKDevEntry.deserialize(value, align=True)[0]
        for value in znp_server._nvram[ExNvIds.TCLK_TABLE].values()
    ]
    used = [e for e in entries if e.extAddr != t.EUI64.convert("00" * 8)]

    assert used
    assert all(e.keyAttributes == t.KeyAttributes.VERIFIED_KEY for e in used)

    await znp.disconnect()
