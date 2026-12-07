-- Wireshark Lua dissector for CDDAP v2 (Coordinated Deadline-Driven Action Protocol)
-- Usage:
--   wireshark -X lua_script:docs/cddap.lua capture.pcap
--   tshark    -X lua_script:docs/cddap.lua -r capture.pcap -Y cddap

local cddap = Proto("cddap", "Coordinated Deadline-Driven Action Protocol (CDDAP)")

local MSG_TYPES = {
    [0] = "HELLO",
    [1] = "HELLO_ACK",
    [2] = "SYNC_REQ",
    [3] = "SYNC_RESP",
    [4] = "EXECUTE_AT",
    [5] = "ACTION_CONFIRM",
    [6] = "ERROR",
    [7] = "BYE",
}

local STATUS_CODES = {
    [0] = "EXECUTED",
    [1] = "DROPPED_LATE",
}

local ERROR_CODES = {
    [1] = "ERR_BAD_MAGIC",
    [2] = "ERR_BAD_VERSION",
    [3] = "ERR_UNKNOWN_TYPE",
    [4] = "ERR_BAD_LENGTH",
    [5] = "ERR_UNKNOWN_CLIENT",
}

-- Common 18-byte v2 header (!BBBBIQH)
local f_magic      = ProtoField.uint8 ("cddap.magic",      "Protocol_ID",       base.HEX)
local f_version    = ProtoField.uint8 ("cddap.version",    "Version",           base.DEC, nil, 0xF0)
local f_msg_type   = ProtoField.uint8 ("cddap.msg_type",   "MsgType",           base.DEC, MSG_TYPES, 0x0F)
local f_client_id  = ProtoField.uint8 ("cddap.client_id",  "Client_ID",         base.DEC)
local f_flags      = ProtoField.uint8 ("cddap.flags",      "Flags",             base.HEX)
local f_seq_num    = ProtoField.uint32("cddap.seq_num",    "Seq_Num",           base.DEC)
local f_timestamp  = ProtoField.uint64("cddap.timestamp",  "Timestamp (us)",    base.DEC)
local f_action_cmd = ProtoField.uint16("cddap.action_cmd", "Action_Cmd",        base.HEX_DEC)

-- SYNC_RESP payload (!QQQ, 24 B)
local f_t1         = ProtoField.uint64("cddap.t1",         "t1 Client Send (us)", base.DEC)
local f_t2         = ProtoField.uint64("cddap.t2",         "t2 Server Recv (us)", base.DEC)
local f_t3         = ProtoField.uint64("cddap.t3",         "t3 Server Send (us)", base.DEC)

-- EXECUTE_AT (!IQ, 12 B) & ACTION_CONFIRM (!IQQqB, 29 B) payloads
local f_cmd_id     = ProtoField.uint32("cddap.cmd_id",     "Command_ID",          base.DEC)
local f_target_us  = ProtoField.uint64("cddap.target_us",  "Target_Time (us)",    base.DEC)
local f_exec_us    = ProtoField.uint64("cddap.exec_us",    "Exec_Time_Est (us)",  base.DEC)
local f_true_us    = ProtoField.uint64("cddap.true_us",    "True_Exec_Time (us)", base.DEC)
local f_offset_us  = ProtoField.int64 ("cddap.offset_us",  "Clock_Offset (us)",   base.DEC)
local f_status     = ProtoField.uint8 ("cddap.status",     "Status",              base.DEC, STATUS_CODES)

-- ERROR payload (!H, 2 B)
local f_error_code = ProtoField.uint16("cddap.error_code", "Error_Code",          base.DEC, ERROR_CODES)

cddap.fields = {
    f_magic, f_version, f_msg_type, f_client_id, f_flags, f_seq_num, f_timestamp, f_action_cmd,
    f_t1, f_t2, f_t3,
    f_cmd_id, f_target_us, f_exec_us, f_true_us, f_offset_us, f_status,
    f_error_code,
}

local ef_malformed = ProtoExpert.new("cddap.malformed", "Malformed CDDAP packet",
                                     expert.group.MALFORMED, expert.severity.ERROR)
cddap.experts = { ef_malformed }

local HEADER_SIZE = 18

function cddap.dissector(buf, pinfo, tree)
    local len = buf:len()
    if len == 0 then return end

    pinfo.cols.protocol = "CDDAP"
    local subtree = tree:add(cddap, buf(), "CDDAP Protocol")

    if len < HEADER_SIZE then
        subtree:add_proto_expert_info(ef_malformed, "Packet shorter than 18-byte v2 header")
        pinfo.cols.info = string.format("Malformed (< 18 B: %d B)", len)
        return
    end

    local magic = buf(0, 1):uint()
    local ver_type = buf(1, 1):uint()
    local ver = bit.rshift(ver_type, 4)
    local mtype = bit.band(ver_type, 0x0F)
    local cid = buf(2, 1):uint()
    local seq = buf(4, 4):uint()
    local act = buf(16, 2):uint()

    local htree = subtree:add(cddap, buf(0, HEADER_SIZE), "Header (18 bytes)")
    htree:add(f_magic,      buf(0, 1))
    htree:add(f_version,    buf(1, 1))
    htree:add(f_msg_type,   buf(1, 1))
    htree:add(f_client_id,  buf(2, 1))
    htree:add(f_flags,      buf(3, 1))
    htree:add(f_seq_num,    buf(4, 4))
    htree:add(f_timestamp,  buf(8, 8))
    htree:add(f_action_cmd, buf(16, 2))

    if magic ~= 0xCD or ver ~= 2 or MSG_TYPES[mtype] == nil then
        subtree:add_proto_expert_info(ef_malformed, "Invalid magic, version, or message type")
        pinfo.cols.info = string.format("Invalid header (magic=0x%02x ver=%d type=%d)", magic, ver, mtype)
        return
    end

    local mname = MSG_TYPES[mtype]
    local plen = len - HEADER_SIZE
    local info = string.format("%-14s cid=%d seq=%d", mname, cid, seq)

    if mtype == 0 or mtype == 1 or mtype == 2 or mtype == 7 then
        if plen ~= 0 then
            subtree:add_proto_expert_info(ef_malformed, mname .. " expects 0-byte payload")
        end
    elseif mtype == 3 then -- SYNC_RESP (24 B)
        if plen == 24 then
            local ptree = subtree:add(cddap, buf(18, 24), "SYNC_RESP Payload (24 bytes)")
            ptree:add(f_t1, buf(18, 8))
            ptree:add(f_t2, buf(26, 8))
            ptree:add(f_t3, buf(34, 8))
        else
            subtree:add_proto_expert_info(ef_malformed, "SYNC_RESP expects 24-byte payload")
        end
    elseif mtype == 4 then -- EXECUTE_AT (12 B)
        if plen == 12 then
            local ptree = subtree:add(cddap, buf(18, 12), "EXECUTE_AT Payload (12 bytes)")
            local cmd_id = buf(18, 4):uint()
            ptree:add(f_cmd_id,    buf(18, 4))
            ptree:add(f_target_us, buf(22, 8))
            info = string.format("%s cmd=%d action=0x%04x", info, cmd_id, act)
        else
            subtree:add_proto_expert_info(ef_malformed, "EXECUTE_AT expects 12-byte payload")
        end
    elseif mtype == 5 then -- ACTION_CONFIRM (29 B)
        if plen == 29 then
            local ptree = subtree:add(cddap, buf(18, 29), "ACTION_CONFIRM Payload (29 bytes)")
            local cmd_id = buf(18, 4):uint()
            local st = buf(46, 1):uint()
            ptree:add(f_cmd_id,    buf(18, 4))
            ptree:add(f_exec_us,   buf(22, 8))
            ptree:add(f_true_us,   buf(30, 8))
            ptree:add(f_offset_us, buf(38, 8))
            ptree:add(f_status,    buf(46, 1))
            info = string.format("%s cmd=%d status=%s action=0x%04x",
                                 info, cmd_id, STATUS_CODES[st] or tostring(st), act)
        else
            subtree:add_proto_expert_info(ef_malformed, "ACTION_CONFIRM expects 29-byte payload")
        end
    elseif mtype == 6 then -- ERROR (2 B)
        if plen == 2 then
            local ptree = subtree:add(cddap, buf(18, 2), "ERROR Payload (2 bytes)")
            local ecode = buf(18, 2):uint()
            ptree:add(f_error_code, buf(18, 2))
            info = string.format("%s code=%s", info, ERROR_CODES[ecode] or tostring(ecode))
        else
            subtree:add_proto_expert_info(ef_malformed, "ERROR expects 2-byte payload")
        end
    end

    pinfo.cols.info = info
end

local udp_port = DissectorTable.get("udp.port")
udp_port:add(5005, cddap)
