import asyncio
import gc
import logging

import pytest
from zigpy.exceptions import DeliveryError

import zigpy_znp.commands as c
import zigpy_znp.config as conf
from zigpy_znp.exceptions import CommandNotRecognized, InvalidCommandResponse
from zigpy_znp.frames import GeneralFrame
import zigpy_znp.types as t


async def test_callback_rsp(connected_znp):
    znp, znp_server = connected_znp

    def send_responses():
        znp_server.send(c.AF.DataRequest.Rsp(Status=t.Status.SUCCESS))
        znp_server.send(
            c.AF.DataConfirm.Callback(Endpoint=56, TSN=1, Status=t.Status.SUCCESS)
        )

    asyncio.get_running_loop().call_soon(send_responses)

    # The UART sometimes replies with a SRSP and an AREQ faster than
    # we can register callbacks for both. This method is a workaround.
    response = await znp.request_callback_rsp(
        request=c.AF.DataRequest.Req(
            DstAddr=0x1234,
            DstEndpoint=56,
            SrcEndpoint=78,
            ClusterId=90,
            TSN=1,
            Options=c.af.TransmitOptions.SUPPRESS_ROUTE_DISC_NETWORK,
            Radius=30,
            Data=b"hello",
        ),
        RspStatus=t.Status.SUCCESS,
        callback=c.AF.DataConfirm.Callback(partial=True, Endpoint=56, TSN=1),
    )

    # Our response is the callback, not the confirmation response
    assert response == c.AF.DataConfirm.Callback(
        Endpoint=56, TSN=1, Status=t.Status.SUCCESS
    )


async def test_cleanup_timeout_internal(connected_znp):
    znp, znp_server = connected_znp
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_SREQ_TIMEOUT] = 0.1
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_ARSP_TIMEOUT] = 0.1

    assert not any(znp._listeners.values())

    with pytest.raises(asyncio.TimeoutError):
        await znp.request(c.UTIL.TimeAlive.Req())

    # We should be cleaned up
    assert not any(znp._listeners.values())


async def test_cleanup_timeout_external(connected_znp):
    znp, znp_server = connected_znp

    assert not any(znp._listeners.values())

    # This request will timeout because we didn't send anything back
    with pytest.raises(asyncio.TimeoutError):
        async with asyncio.timeout(0.1):
            await znp.request(c.UTIL.TimeAlive.Req())

    # We should be cleaned up
    assert not any(znp._listeners.values())


async def test_callback_rsp_cleanup_timeout_external(connected_znp):
    znp, znp_server = connected_znp

    assert not any(znp._listeners.values())

    # This request will timeout because we didn't send anything back
    with pytest.raises(asyncio.TimeoutError):
        async with asyncio.timeout(0.1):
            await znp.request_callback_rsp(
                request=c.UTIL.TimeAlive.Req(),
                callback=c.SYS.ResetInd.Callback(partial=True),
            )

    # We should be cleaned up
    assert not any(znp._listeners.values())


@pytest.mark.parametrize("background", [False, True])
async def test_callback_rsp_cleanup_timeout_internal(background, connected_znp):
    znp, znp_server = connected_znp
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_SREQ_TIMEOUT] = 0.1
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_ARSP_TIMEOUT] = 0.1

    assert not any(znp._listeners.values())

    # This request will timeout because we didn't send anything back
    with pytest.raises(asyncio.TimeoutError):
        await znp.request_callback_rsp(
            request=c.UTIL.TimeAlive.Req(),
            callback=c.SYS.ResetInd.Callback(partial=True),
            background=background,
        )

    # We should be cleaned up
    assert not any(znp._listeners.values())


async def test_callback_rsp_background_timeout(connected_znp, mocker):
    znp, znp_server = connected_znp
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_SREQ_TIMEOUT] = 0.1
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_ARSP_TIMEOUT] = 1.0

    mocker.spy(znp, "_unhandled_command")

    async def replier(req):
        # SREQ reply works
        await asyncio.sleep(0.05)
        yield c.UTIL.TimeAlive.Rsp(Seconds=123)

        # And the callback will arrive before the AREQ timeout
        await asyncio.sleep(0.9)
        yield c.SYS.ResetInd.Callback(
            Reason=t.ResetReason.PowerUp,
            TransportRev=0x00,
            ProductId=0x12,
            MajorRel=0x01,
            MinorRel=0x02,
            MaintRel=0x03,
        )

    reply = znp_server.reply_once_to(c.UTIL.TimeAlive.Req(), responses=replier)

    await znp.request_callback_rsp(
        request=c.UTIL.TimeAlive.Req(),
        callback=c.SYS.ResetInd.Callback(partial=True),
        background=True,
    )

    await reply

    # We should be cleaned up
    assert not any(znp._listeners.values())

    # Command was properly handled
    assert len(znp._unhandled_command.mock_calls) == 0


async def test_callback_rsp_background_missing(connected_znp, mocker):
    znp, znp_server = connected_znp
    znp._config[conf.CONF_ZNP_CONFIG][conf.CONF_ARSP_TIMEOUT] = 0.1

    exception_handler = mocker.Mock()
    asyncio.get_running_loop().set_exception_handler(exception_handler)

    znp_server.reply_once_to(
        c.UTIL.TimeAlive.Req(), responses=[c.UTIL.TimeAlive.Rsp(Seconds=123)]
    )

    # The callback never arrives
    await znp.request_callback_rsp(
        request=c.UTIL.TimeAlive.Req(),
        callback=c.SYS.ResetInd.Callback(partial=True),
        background=True,
    )

    await asyncio.sleep(0.2)
    gc.collect()

    # Nothing awaits the task that waits for it, its timeout is not an error
    assert exception_handler.call_count == 0
    assert not any(znp._listeners.values())


async def test_callback_rsp_cleanup_concurrent(connected_znp, mocker):
    znp, znp_server = connected_znp

    mocker.spy(znp, "_unhandled_command")

    assert not any(znp._listeners.values())

    def send_responses():
        znp_server.send(c.UTIL.TimeAlive.Rsp(Seconds=123))
        znp_server.send(c.UTIL.TimeAlive.Rsp(Seconds=456))
        znp_server.send(c.SYS.OSALTimerExpired.Callback(Id=0xAB))
        znp_server.send(c.SYS.OSALTimerExpired.Callback(Id=0xCD))

    asyncio.get_running_loop().call_soon(send_responses)

    callback_rsp = await znp.request_callback_rsp(
        request=c.UTIL.TimeAlive.Req(),
        callback=c.SYS.OSALTimerExpired.Callback(partial=True),
    )

    # We should be cleaned up
    assert not any(znp._listeners.values())

    assert callback_rsp == c.SYS.OSALTimerExpired.Callback(Id=0xAB)

    # Even though all four requests were sent in the same tick, they should be handled
    # correctly by request_callback_rsp and in the correct order
    assert znp._unhandled_command.mock_calls == [
        mocker.call(c.UTIL.TimeAlive.Rsp(Seconds=456)),
        mocker.call(c.SYS.OSALTimerExpired.Callback(Id=0xCD)),
    ]


async def test_znp_request_kwargs(connected_znp):
    znp, znp_server = connected_znp

    # Invalid format
    with pytest.raises(KeyError):
        await znp.request(c.SYS.Ping.Req(), foo=0x01)

    # Valid format, invalid name
    with pytest.raises(KeyError):
        await znp.request(c.SYS.Ping.Req(), RspFoo=0x01)

    # Valid format, valid name
    ping_rsp = c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS)
    asyncio.get_running_loop().call_soon(znp_server.send, ping_rsp)
    assert (
        await znp.request(c.SYS.Ping.Req(), RspCapabilities=t.MTCapabilities.SYS)
    ) == ping_rsp

    # Commands with no response (not an empty response!) can still be sent
    reset_req = c.SYS.ResetReq.Req(Type=t.ResetType.Soft)
    reset_req_received = znp_server.wait_for_response(reset_req)
    reset_rsp = await znp.request(reset_req)

    assert (await reset_req_received) == reset_req
    assert reset_rsp is None

    # You cannot send anything but requests
    with pytest.raises(ValueError):
        await znp.request(c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS))

    # You cannot send callbacks
    with pytest.raises(ValueError):
        await znp.request(
            c.SYS.ResetInd.Callback(
                Reason=t.ResetReason.PowerUp,
                TransportRev=0x00,
                ProductId=0x12,
                MajorRel=0x01,
                MinorRel=0x02,
                MaintRel=0x03,
            )
        )


async def test_znp_request_not_recognized(connected_znp):
    znp, _ = connected_znp

    # An error is raise when a bad request is sent
    request = c.SYS.Ping.Req()
    unknown_rsp = c.RPCError.CommandNotRecognized.Rsp(
        ErrorCode=c.rpc_error.ErrorCode.InvalidCommandId, RequestHeader=request.header
    )

    with pytest.raises(CommandNotRecognized):
        asyncio.get_running_loop().call_soon(znp.frame_received, unknown_rsp.to_frame())
        await znp.request(request)


async def test_znp_request_wrong_params(connected_znp):
    znp, _ = connected_znp

    # You cannot specify response kwargs for responses with no response
    with pytest.raises(ValueError):
        await znp.request(c.SYS.ResetReq.Req(Type=t.ResetType.Soft), foo=0x01)

    # An error is raised when a response with bad params is received
    with pytest.raises(InvalidCommandResponse):
        asyncio.get_running_loop().call_soon(
            znp.frame_received,
            c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS).to_frame(),
        )
        await znp.request(c.SYS.Ping.Req(), RspCapabilities=t.MTCapabilities.APP)


async def test_znp_sreq_srsp(connected_znp):
    znp, _ = connected_znp

    # Each SREQ must have a corresponding SRSP, so this will fail
    with pytest.raises(asyncio.TimeoutError):
        async with asyncio.timeout(0.5):
            await znp.request(c.SYS.Ping.Req())

    # This will work
    ping_rsp = c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS)
    asyncio.get_running_loop().call_soon(znp.frame_received, ping_rsp.to_frame())

    await znp.request(c.SYS.Ping.Req())


async def test_znp_unknown_frame(connected_znp, caplog):
    znp, _ = connected_znp

    frame = GeneralFrame(
        header=t.CommandHeader(0xFFFF),
        data=b"Frame Data",
    )

    caplog.set_level(logging.ERROR)
    znp.frame_received(frame)

    # Unknown frames are logged in their entirety but an error is not thrown
    assert repr(frame) in caplog.text


@pytest.mark.parametrize(
    ("command_id", "data"),
    [
        # Power_Desc_rsp: really cluster 0xFF03, sent by a remote to the ZDO endpoint
        (0x83, b"\xf1\xf4\x4c\x01\x03\x01\x01\x03"),
        # Active_EP_rsp: an error without the endpoint count
        (0x85, b"\x34\x12\x81\x34\x12"),
        # Match_Desc_rsp: garbage instead of the endpoint list
        (0x86, b"\x83\xf6\x00\x83\xf6\xac"),
        # Parent_annce_rsp: garbage after the error
        (0x9F, b"\x13\xdb\x84\x01\x21"),
        # Not a ZDO response at all: cluster 0xFF0B
        (0x8B, b"\xf1\xf4\x4c\x01"),
        # Mgmt_Bind_rsp: NOT_SUPPORTED, without the table
        (0xB3, b"\x42\xca\x84"),
    ],
)
async def test_handling_broken_zdo_responses(connected_znp, caplog, command_id, data):
    znp, _ = connected_znp

    frame = GeneralFrame(
        header=t.CommandHeader(
            id=command_id, subsystem=t.Subsystem.ZDO, type=t.CommandType.AREQ
        ),
        data=data,
    )

    # zigpy receives the response as `ZDO.MsgCbIncoming`
    caplog.set_level(logging.DEBUG)
    assert znp.frame_received(frame) is False

    (record,) = [r for r in caplog.records if repr(frame) in r.getMessage()]
    assert record.levelname == "DEBUG"


async def test_handling_zdo_default_error_rsp(connected_znp, caplog):
    znp, _ = connected_znp

    # Z-Stack sends a failed Simple_Desc_rsp (here INVALID_EP from 0xDED6) as a
    # default error response, sharing its ID with `ZDO.StateChangeInd`
    frame = GeneralFrame(
        header=t.CommandHeader(
            id=0xC0, subsystem=t.Subsystem.ZDO, type=t.CommandType.AREQ
        ),
        data=b"\xd6\xde\x82",
    )

    caplog.set_level(logging.WARNING)
    assert znp.frame_received(frame) is False
    assert not caplog.records


async def test_handling_unknown_bad_command_parsing(connected_znp):
    znp, _ = connected_znp

    bad_frame = GeneralFrame(
        header=t.CommandHeader(
            id=0xCB, subsystem=t.Subsystem.ZDO, type=t.CommandType.AREQ
        ),
        data=b"\x13\xdb\x84\x01\x21",
    )

    with pytest.raises(ValueError):
        znp.frame_received(bad_frame)


async def test_send_failure_when_disconnected(connected_znp):
    znp, _ = connected_znp
    znp._uart = None

    with pytest.raises(DeliveryError) as e:
        await znp.request(c.SYS.Ping.Req())

    assert "Coordinator is disconnected" in str(e.value)


async def test_send_failure_when_connection_lost(connected_znp):
    znp, znp_server = connected_znp

    # The port is gone but nothing has called `disconnect` yet
    znp_server._uart._transport.close()
    assert znp._uart is not None

    with pytest.raises(DeliveryError) as e:
        await znp.request(c.SYS.Ping.Req())

    assert "Coordinator is disconnected" in str(e.value)
    assert not any(znp._listeners.values())


async def test_send_failure_when_port_closing(connected_znp, mocker):
    znp, _ = connected_znp

    # The transport is closing the lost port and has not called `connection_lost` yet
    transport = znp._uart._transport
    mocker.patch.object(transport, "is_closing", return_value=True)
    mocker.patch.object(transport, "write", side_effect=OSError("device disconnected"))

    with pytest.raises(DeliveryError) as e:
        await znp.request(c.SYS.Ping.Req())

    assert "Coordinator is disconnected" in str(e.value)
    assert not any(znp._listeners.values())


async def test_queued_request_fails_when_disconnecting(connected_znp):
    znp, _ = connected_znp

    # The first request never gets a response, the second one waits for the lock
    sent = asyncio.create_task(znp.request(c.SYS.Ping.Req()))
    queued = asyncio.create_task(znp.request(c.UTIL.TimeAlive.Req()))
    await asyncio.sleep(0.01)

    await znp.disconnect()
    await asyncio.wait([sent, queued], timeout=1)

    with pytest.raises(DeliveryError) as e:
        queued.result()

    assert "Coordinator is disconnected" in str(e.value)
    assert not any(znp._listeners.values())


async def test_request_priority(connected_znp):
    znp, _ = connected_znp

    def priority(req):
        return znp.get_request_priority(req(partial=True))

    assert (
        priority(c.SYS.ResetReq.Req)
        > priority(c.SYS.Ping.Req)
        > priority(c.SYS.Version.Req)
        > priority(c.AF.DataRequestExt.Req)
        == priority(c.AF.DataRequestSrcRtg.Req)
    )


async def test_request_priority_order(connected_znp):
    znp, znp_server = connected_znp
    order = []

    for req, rsp in [
        (c.UTIL.TimeAlive.Req(), c.UTIL.TimeAlive.Rsp(Seconds=1)),
        (
            c.UTIL.AssocRemove.Req(partial=True),
            c.UTIL.AssocRemove.Rsp(Status=t.Status.SUCCESS),
        ),
        (c.SYS.Ping.Req(), c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS)),
    ]:
        znp_server.callback_for_response(req, lambda r: order.append(type(r)))
        znp_server.reply_to(req, responses=[rsp])

    # The first request is sent immediately, the others wait for its response
    await asyncio.gather(
        znp.request(c.UTIL.TimeAlive.Req()),
        znp.request(c.UTIL.AssocRemove.Req(IEEE=t.EUI64.convert("00" * 8))),
        znp.request(c.SYS.Ping.Req()),
        znp.request(c.UTIL.TimeAlive.Req()),
    )

    assert order == [
        c.UTIL.TimeAlive.Req,
        c.SYS.Ping.Req,
        c.UTIL.TimeAlive.Req,
        c.UTIL.AssocRemove.Req,
    ]
