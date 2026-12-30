import pytest

import zigpy_znp.types as t

from ..conftest import FORMED_DEVICES

GROUP = t.GroupId(0x0B84)
ENDPOINT = 242


@pytest.mark.parametrize("device", FORMED_DEVICES)
async def test_subscribe_to_multicast_group(device, make_application, caplog):
    app, znp_server = make_application(server_cls=device)
    await app.startup(auto_form=False)

    await app.subscribe_to_multicast_group(GROUP, endpoint_id=ENDPOINT)
    assert znp_server.aps_groups == {(ENDPOINT, GROUP): t.CharacterString("")}

    # Subscribing again is a no-op
    await app.subscribe_to_multicast_group(GROUP, endpoint_id=ENDPOINT)
    assert znp_server.aps_groups == {(ENDPOINT, GROUP): t.CharacterString("")}
    assert "Failed to add endpoint" not in caplog.text

    await app.shutdown()


@pytest.mark.parametrize("device", FORMED_DEVICES)
async def test_subscribe_to_multicast_group_table_full(
    device, make_application, caplog
):
    app, znp_server = make_application(server_cls=device)
    await app.startup(auto_form=False)

    znp_server.aps_groups_max = 0

    # zigpy subscribes during startup, so a failure must not raise
    await app.subscribe_to_multicast_group(GROUP, endpoint_id=ENDPOINT)
    assert znp_server.aps_groups == {}
    assert "Failed to add endpoint 242 to group" in caplog.text

    await app.shutdown()


@pytest.mark.parametrize("device", FORMED_DEVICES)
async def test_unsubscribe_from_multicast_group(device, make_application):
    app, znp_server = make_application(server_cls=device)
    await app.startup(auto_form=False)

    znp_server.aps_groups[ENDPOINT, GROUP] = t.CharacterString("")

    await app.unsubscribe_from_multicast_group(GROUP, endpoint_id=ENDPOINT)
    assert znp_server.aps_groups == {}

    # Leaving a group that is not in the table does not fail
    await app.unsubscribe_from_multicast_group(GROUP, endpoint_id=ENDPOINT)
    assert znp_server.aps_groups == {}

    await app.shutdown()
