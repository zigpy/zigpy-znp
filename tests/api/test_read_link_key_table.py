import pytest
import zigpy.state
import zigpy.zdo.types as zdo_t

import zigpy_znp.types as t
from zigpy_znp.types.nvids import ExNvIds, OsalNvIds
from zigpy_znp.znp import security

from ..conftest import FORMED_ZSTACK3_DEVICES

TCLK_SEED = t.KeyData(range(16))

# Link keys that aren't derived from the TCLK seed
DEVICES = [
    security.StoredDevice(
        node_info=zigpy.state.NodeInfo(
            nwk=0x1000 + i,
            ieee=t.EUI64([i + 1] * 8),
            logical_type=zdo_t.LogicalType.EndDevice,
        ),
        key=zigpy.state.Key(
            key=t.KeyData([0x10 * (i + 1) + j for j in range(16)]),
            tx_counter=100 + i,
            rx_counter=200 + i,
            partner_ieee=t.EUI64([i + 1] * 8),
        ),
        is_child=True,
    )
    for i in range(3)
]


async def read_keys(znp):
    """Read out all three devices and return their keys."""

    devices = await security.read_devices(znp, tclk_seed=TCLK_SEED)
    assert [d.node_info.ieee for d in devices] == [d.node_info.ieee for d in DEVICES]

    return [d.key for d in devices]


@pytest.mark.parametrize(
    "num_entries, unused_slot",
    [
        # Z-Stack 3.0 frees a slot in place and lowers the number of entries
        pytest.param(
            2, {"AddressManagerIndex": 0xFFFE, "AuthenticationState": 0}, id="freed"
        ),
        # Z-Stack 3.x.0 can write uninitialized memory after that
        pytest.param(0xABCD, {"AuthenticationState": 0xAB}, id="bad-header"),
        pytest.param(3, {"AddressManagerIndex": 0xABCD}, id="bad-address"),
        pytest.param(3, {"LinkKeyNvId": 0xABCD}, id="bad-key-high"),
        pytest.param(3, {"LinkKeyNvId": 0x0100}, id="bad-key-low"),
    ],
)
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_read_link_keys_unused_slot(
    device, num_entries, unused_slot, make_connected_znp
):
    znp, znp_server = await make_connected_znp(server_cls=device)
    nvram = znp_server._nvram[ExNvIds.LEGACY]
    align = znp.nvram.align_structs

    await security.write_devices(znp, DEVICES, counter_increment=0, tclk_seed=TCLK_SEED)
    assert await read_keys(znp) == [d.key for d in DEVICES]

    slots, remaining = t.APSLinkKeyTable.deserialize(
        nvram[OsalNvIds.APS_LINK_KEY_TABLE], align=align
    )
    assert len(slots) == 3
    assert not remaining

    slots[0] = slots[0].replace(**unused_slot)
    table = t.uint16_t(num_entries).serialize()
    table += b"".join([slot.serialize(align=align) for slot in slots])
    nvram[OsalNvIds.APS_LINK_KEY_TABLE] = table

    assert await read_keys(znp) == [None, DEVICES[1].key, DEVICES[2].key]

    await znp.disconnect()


@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_read_link_keys_duplicate_slot(device, make_connected_znp):
    """A later slot doesn't replace the key from the first slot of an address."""

    znp, znp_server = await make_connected_znp(server_cls=device)
    nvram = znp_server._nvram[ExNvIds.LEGACY]
    align = znp.nvram.align_structs

    await security.write_devices(znp, DEVICES, counter_increment=0, tclk_seed=TCLK_SEED)

    slots, _ = t.APSLinkKeyTable.deserialize(
        nvram[OsalNvIds.APS_LINK_KEY_TABLE], align=align
    )
    slots[2] = slots[2].replace(AddressManagerIndex=slots[0].AddressManagerIndex)
    nvram[OsalNvIds.APS_LINK_KEY_TABLE] = slots.serialize(align=align)

    assert await read_keys(znp) == [DEVICES[0].key, DEVICES[1].key, None]

    await znp.disconnect()


@pytest.mark.parametrize("trailing", [b"\x00", b"\xff" * 4])
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_read_link_keys_trailing_bytes(device, trailing, make_connected_znp):
    """Trailing bytes that don't fill a slot don't fail the backup."""

    znp, znp_server = await make_connected_znp(server_cls=device)
    await security.write_devices(znp, DEVICES, counter_increment=0, tclk_seed=TCLK_SEED)
    znp_server._nvram[ExNvIds.LEGACY][OsalNvIds.APS_LINK_KEY_TABLE] += trailing

    assert await read_keys(znp) == [d.key for d in DEVICES]

    await znp.disconnect()


@pytest.mark.parametrize(
    "user",
    [
        t.AddrMgrUserType.Assoc,
        t.AddrMgrUserType.Assoc | t.AddrMgrUserType.Binding,
    ],
)
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_read_link_keys_released_address(device, user, make_connected_znp):
    """A link key table slot can outlive the `Security` user of its address."""

    znp, _ = await make_connected_znp(server_cls=device)
    await security.write_devices(znp, DEVICES, counter_increment=0, tclk_seed=TCLK_SEED)

    entries = await security.read_addr_manager_entries(znp)
    entries[1] = entries[1].replace(type=user)
    await security.write_addr_manager_entries(znp, entries)

    assert await read_keys(znp) == [DEVICES[0].key, None, DEVICES[2].key]

    await znp.disconnect()
