import pytest
import zigpy.state
import zigpy.zdo.types as zdo_t

import zigpy_znp.types as t
from zigpy_znp.types.nvids import ExNvIds, OsalNvIds
from zigpy_znp.znp import security

from ..conftest import FORMED_ZSTACK3_DEVICES

TCLK_SEED = t.KeyData(range(16))


def unhashed_link_key_devices(count):
    """Devices whose link keys aren't derived from a common TCLK seed."""

    return [
        security.StoredDevice(
            node_info=zigpy.state.NodeInfo(
                nwk=0x1000 + i,
                ieee=t.EUI64([i + 1] * 8),
                logical_type=zdo_t.LogicalType.Router,
            ),
            key=zigpy.state.Key(
                key=t.KeyData([0x10 * (i + 1) + j for j in range(16)]),
                tx_counter=100 + i,
                rx_counter=200 + i,
                partner_ieee=t.EUI64([i + 1] * 8),
            ),
        )
        for i in range(count)
    ]


@pytest.mark.parametrize("num_keys", [0, 1, 2, 3])
@pytest.mark.parametrize("device", FORMED_ZSTACK3_DEVICES)
async def test_write_link_keys_unused_slots(device, num_keys, make_connected_znp):
    """Once the link key table has an entry, Z-Stack loads every slot of it that isn't
    marked as unused with an invalid address manager index."""

    znp, znp_server = await make_connected_znp(server_cls=device)
    nvram = znp_server._nvram[ExNvIds.LEGACY]
    table_size = len(nvram[OsalNvIds.APS_LINK_KEY_TABLE])

    await security.write_devices(
        znp, unhashed_link_key_devices(num_keys), tclk_seed=TCLK_SEED
    )

    table = nvram[OsalNvIds.APS_LINK_KEY_TABLE]
    assert len(table) == table_size
    assert table[:2] == bytes([num_keys, 0])

    slots = []
    data = table[2:]

    while data:
        slot, data = t.APSLinkKeyTableEntry.deserialize(
            data, align=znp.nvram.align_structs
        )
        slots.append(slot)

    assert len(slots) == 3
    assert [s.AddressManagerIndex for s in slots[:num_keys]] == list(range(num_keys))

    for slot in slots[num_keys:]:
        assert slot.AddressManagerIndex == 0xFFFE
        assert slot.LinkKeyNvId == OsalNvIds.INVALID_INDEX
        assert slot.AuthenticationState == t.AuthenticationOption.NotAuthenticated

    await znp.disconnect()
