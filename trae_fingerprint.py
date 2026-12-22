"""trae_fingerprint.py —— 统一设备指纹稳定派生模块 (derive_id)

无论是国内版 (api.trae.com.cn / trae-api-cn.mchost.guru) 还是国际版
(core-normal.traeapi.us / core-normal.trae.ai)，均通过本模块基于账号 UID 和
加盐哈希单向派生固定的伪物理设备特征 (machineId / deviceId / sessionId)，
确保每个账号长期来自同一台虚拟物理设备，且多账号之间天然隔离，阻断跨账号关联风控。

Trae 请求头会携带 X-Machine-Id / X-Device-Id / X-Device-Type 等设备字段
（见 trae_client.auth_headers）：
  - machineId  : 由 uid 稳定派生（同一账号永远相同）
  - deviceId   : 由 uid 稳定派生（账号级隔离）
  - sessionId  : 由 uid 稳定派生（会话隔离）
  - request id : 稳定前缀 + 微秒时间戳（防重放且可溯源）
"""
import functools
import hashlib
import os
import time


def derive_id(uid: str, salt: str) -> str:
    """由 uid + salt 稳定派生一个 32 位十六进制设备/会话标识。

    幂等：同一账号每次调用产生相同值，彻底避免随机机器码导致的上游风控。

    长度事实（勿"顺手修正"）：md5().hexdigest() 恒为 32 个十六进制字符，
    因此 [:36] 是防御性切片（对 32 长串为恒等），实际输出恒为 32 位；
    旧注释写作"36 位"属文档漂移，已在本轮与实现对齐。
    若要补齐到 36 位（UUID 形态），会改变所有已入池账号的 machineId /
    sessionId，属破坏性变更：必须 Lead 批准 + 全量账号回归，禁止单方面修改。
    """
    seed = f"{salt}:{uid or 'anonymous'}"
    # md5 hexdigest 恒为 32 字符；[:36] 是恒等切片（防御性保留，结果不变）
    return hashlib.md5(seed.encode("utf-8")).hexdigest()[:36]


def generate_request_id(uid: str) -> str:
    """生成带稳定前缀与微秒时间戳的防风控请求 ID。"""
    prefix = derive_id(uid, "req")
    suffix = str(time.time_ns() % 1000000).zfill(6)
    return f"{prefix}-{suffix}"


def derive_machine_type(uid: str) -> str:
    """稳定派生 18 位去横线的 machine_type（cosy-machinetoken 同形）。"""
    return derive_id(uid, "machinetype").replace("-", "")[:18]


def derive_machine_token(uid: str) -> str:
    """稳定派生 machine_token（base64url 风格的随机串外观）。"""
    raw = hashlib.sha512(f"machinetoken:{uid}".encode("utf-8")).digest()
    import base64
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")[:43]


# ---------------------------------------------------------------------------
# 本机虚拟化状态检测（中文输出）
# ---------------------------------------------------------------------------
# 用途：官方风控（runtime-info.exe）会返回 vmInfo（是否虚拟机 / 平台 / 评分），
# 活动和风控策略可能据此区别对待；看板与 _diag_campaign.py 都展示这份结果。
# 判定来源：
#   1) 官方风控桥 runtime-info.exe 的 vmInfo（最权威：官方客户端就是这么判的）
#   2) 本机交叉校验（CPU 型号字符串 / 系统制造商 / 常见虚拟化驱动文件）
VM_BRANDS_CN = {
    "hyper-v": "Hyper-V（微软）",
    "vmware": "VMware",
    "virtualbox": "Oracle VirtualBox",
    "vbox": "Oracle VirtualBox",
    "kvm": "KVM",
    "qemu": "QEMU",
    "xen": "Xen",
    "parallels": "Parallels",
    "virtual machine": "通用虚拟机",
    "bochs": "Bochs",
    "bhyve": "bhyve",
}

# 常见虚拟机/半虚拟化驱动（存在任一即强烈提示运行在虚拟机内）
_VM_DRIVER_FILES = (
    "vmbus.sys",          # Hyper-V
    "vmci.sys",           # VMware
    "vmhgfs.sys",         # VMware 共享目录
    "vboxguest.sys",      # VirtualBox
    "vboxmouse.sys",      # VirtualBox
    "vmmouse.sys",        # VMware
    "virtio_balloon.sys", # KVM/QEMU
    "viostor.sys",        # KVM/QEMU 存储
    "xenevtchn.sys",      # Xen
)


def vm_brand_cn(brand: str) -> str:
    """虚拟化平台中文名（未知品牌原样返回）。"""
    b = str(brand or "").strip()
    if not b:
        return ""
    low = b.lower()
    for key, cn in VM_BRANDS_CN.items():
        if key in low:
            return cn
    return b


def _vm_level_cn(score):
    """风控评分 -> 中文档位。"""
    try:
        s = int(score)
    except (TypeError, ValueError):
        return "未知"
    if s >= 70:
        return "高"
    if s >= 40:
        return "中"
    if s > 0:
        return "低"
    return "无"


def _local_vm_evidence():
    """本机交叉校验：返回 (evidence 列表, 品牌提示 或 '')。全部中文描述。"""
    evidence, hint = [], ""
    # 1) CPU 型号字符串（注册表 / /proc/cpuinfo）
    cpu = ""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = str(winreg.QueryValueEx(k, "ProcessorNameString")[0])
            with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\BIOS") as k:
                maker = str(winreg.QueryValueEx(k, "SystemManufacturer")[0])
                model = str(winreg.QueryValueEx(k, "SystemProductName")[0])
            if maker or model:
                evidence.append("系统制造商/型号：%s %s" % (maker, model))
                for token in ("VMware", "VirtualBox", "Virtual Machine",
                              "KVM", "QEMU", "Xen", "Parallels", "Hyper-V"):
                    if token.lower() in (maker + " " + model).lower():
                        hint = hint or token
                        break
        except Exception:
            pass
    else:
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for line in text.splitlines():
                if line.lower().startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
            if "hypervisor" in text.lower():
                evidence.append("CPU 标志含 hypervisor（运行在虚拟机监控程序之上）")
        except Exception:
            pass
    if cpu:
        evidence.append("处理器型号：%s" % cpu)
        for token in ("Virtual CPU", "VirtualBox", "VMware", "QEMU",
                      "KVM", "Xeon Platinum 8", "Virtual Machine"):
            if token.lower() in cpu.lower():
                hint = hint or token
                break
    # 2) 常见虚拟化驱动文件
    if os.name == "nt":
        drv = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows",
                           "System32", "drivers")
        found = [f for f in _VM_DRIVER_FILES
                 if os.path.isfile(os.path.join(drv, f))]
        if found:
            evidence.append("检测到虚拟化驱动：%s" % ", ".join(sorted(found)))
            if not hint:
                low = " ".join(found).lower()
                hint = ("Hyper-V" if "vmbus" in low else
                        "VMware" if "vmci" in low or "vmhgfs" in low or "vmmouse" in low else
                        "VirtualBox" if "vbox" in low else
                        "KVM/QEMU" if "virtio" in low or "viostor" in low else
                        "Xen" if "xen" in low else "")
    return evidence, hint


def vm_status(bridge_vm_info=None, bridge_available=None):
    """本机虚拟化状态（中文输出），供看板 / 体检脚本共用。

    bridge_vm_info：官方风控桥 runtime-info.exe 返回的 vmInfo（最权威）
    bridge_available：官方风控桥是否可用（None=未知）

    返回：
      {is_vm, level(高/中/低/无/未知), score, brand, brand_cn,
       vm_type_code, source(runtime-info/local/none), evidence[], summary}
    """
    evidence, hint = _local_vm_evidence()
    info = bridge_vm_info if isinstance(bridge_vm_info, dict) else {}
    is_vm = info.get("isVm")
    score = info.get("percentage")
    brand = str(info.get("brand") or "") or hint
    if is_vm is None:
        # 桥不可用/无结果：退化为本机交叉校验结论
        is_vm = bool(hint) or any("虚拟化驱动" in e or "hypervisor" in e
                                 for e in evidence)
        source = "local" if (evidence or bridge_available is None) else "runtime-info"
    else:
        source = "runtime-info"
    if info:
        evidence.insert(0, "官方风控判定：%s（评分 %s，类型码 %s）"
                        % ("是虚拟机" if is_vm else "不是虚拟机",
                           score if score is not None else "-",
                           info.get("vmTypeCode") if info.get("vmTypeCode") is not None else "-"))
    brand_cn = vm_brand_cn(brand)
    if is_vm and brand_cn:
        summary = "本机运行在虚拟机中（%s，风控评分 %s/100）" % (brand_cn, score if score is not None else "-")
    elif is_vm:
        summary = "本机疑似运行在虚拟机中（未识别虚拟化平台）"
    else:
        summary = "未检测到虚拟化运行环境（物理机）"
    if source == "local":
        summary += "；官方风控桥不可用，以上为本机交叉校验结果"
    return {
        "is_vm": bool(is_vm),
        "level": _vm_level_cn(score) if is_vm else "无",
        "score": score if score is not None else None,
        "brand": brand,
        "brand_cn": brand_cn,
        "vm_type_code": info.get("vmTypeCode"),
        "source": source,
        "evidence": evidence,
        "summary": summary,
    }


def get_desktop_fingerprint(uid: str, nickname: str = "", os_name: str = "win32") -> dict:
    """生成上报事件所需的标准完整桌面端指纹（行为事件上报用）。"""
    now = int(time.time() * 1000)
    return {
        "timezone": "Asia/Shanghai",
        "reportDelay": 2000,
        "userId": uid,
        "username": nickname,
        "userNickname": nickname,
        "product": "SaaS",
        "releaseDate": 1789036585355,
        "commit": "b014a3198565189578a96e6a525e9d92be107cab",
        "ideName": "Trae",
        "ideType": "Trae",
        "ideVersion": "3.6.2",
        "machineId": derive_id(uid, "machine"),
        "sessionId": derive_id(uid, "session"),
        "extName": "trae-desktop",
        "extVersion": "3.6.2",
        "os": os_name,
        "arch": "x64",
        "osVersion": "10.0.26220",
        "cpuCores": 20,
        "memorySize": 24,
        "timestamp": now,
        "presentAt": now,
    }

# ---------------------------------------------------------------------------
# Trae 客户端设备指纹（IDE 数据面 X-Device-* / X-Machine-Id 头）
# ---------------------------------------------------------------------------
# 事实来源：.team/PROTOCOL.md 第二节；本机 Desktop 3.6.2 / CN 3.4.3 实测抓包。
# 官方客户端在同一账号上长期复用同一组设备头，跨账号绝不共享（风控关联面）。
# 这里的派生全部是"由 uid 单向派生"的纯函数：同 uid 恒等，不同 uid 互异。
def trae_machine_id(uid: str) -> str:
    """64 位十六进制 machineId（与官方客户端同形；实测样例即 sha256 长度）。"""
    seed = "trae-machine:%s" % (str(uid or "").strip() or "anonymous")
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def trae_device_id(uid: str) -> str:
    """数值型 X-Device-Id。

    官方客户端直接复用账号 userId（19 位数字串）。uid 非纯数字时（导入的
    第三方账号）从 sha256 稳定取 19 位数字，避免退化成随机设备号。
    """
    raw = str(uid or "").strip()
    if raw.isdigit():
        return raw
    digest = int(hashlib.sha256(("trae-device:%s" % (raw or "anonymous")).encode("utf-8")).hexdigest()[:16], 16)
    return str(10 ** 18 + digest % (9 * 10 ** 18))


@functools.lru_cache(maxsize=1)
def _win_hardware_brand() -> str:
    """Windows: 厂商 + 机型（官方样例 'TX Gaming FX608JMR_FX608JMR'）。"""
    if os.name != "nt":
        return "unknown"
    try:
        import winreg  # 仅 Windows 可用
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\BIOS") as key:
            maker = str(winreg.QueryValueEx(key, "SystemManufacturer")[0] or "").strip()
            model = str(winreg.QueryValueEx(key, "SystemProductName")[0] or "").strip()
        brand = " ".join(x for x in (maker, model) if x).strip()
        return brand or "Default string"
    except Exception:
        return "Default string"


@functools.lru_cache(maxsize=1)
def _win_os_version() -> str:
    """Windows: 营销名 + 版本（官方样例 'Windows 11 Pro'）。"""
    if os.name != "nt":
        return "Linux"
    product, edition = "Windows", ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            product = str(winreg.QueryValueEx(key, "ProductName")[0] or "Windows").strip()
            try:
                edition = str(winreg.QueryValueEx(key, "EditionID")[0] or "").strip()
            except OSError:
                edition = ""
            try:
                build = int(str(winreg.QueryValueEx(key, "CurrentBuild")[0]))
            except (OSError, ValueError):
                build = 0
        if build >= 22000 and product.startswith("Windows 10"):
            product = product.replace("Windows 10", "Windows 11", 1)
        if edition and edition.lower() not in product.lower():
            product = "%s %s" % (product, edition)
    except Exception:
        pass
    return product or "Windows"


def trae_device_brand() -> str:
    """X-Device-Brand 原值（未编码）。"""
    return _win_hardware_brand()


def trae_os_version() -> str:
    """X-Os-Version 原值（未编码）。"""
    return _win_os_version()


def trae_device_headers(uid: str) -> dict:
    """IDE 数据面设备头（已按官方形态 URL 编码，可直接塞进 headers）。

    只含与"设备"相关的稳定字段；鉴权头由 trae_client.auth_headers 负责。
    """
    import urllib.parse
    return {
        "X-Device-Cpu": "Intel",
        "X-Device-Id": trae_device_id(uid),
        "X-Machine-Id": trae_machine_id(uid),
        "X-Device-Brand": urllib.parse.quote(trae_device_brand(), safe=""),
        "X-Device-Type": "windows",
        "X-Os-Version": urllib.parse.quote(trae_os_version(), safe=""),
    }


def trae_request_id() -> str:
    """X-Request-Id：每次请求唯一（uuid4），与账号设备指纹解耦。"""
    import uuid
    return str(uuid.uuid4())


def get_trae_fingerprint(uid: str) -> dict:
    """Trae 客户端指纹汇总（看板/诊断展示用，不含 token）。"""
    return {
        "ideName": "Trae",
        "userId": str(uid or ""),
        "machineId": trae_machine_id(uid),
        "deviceId": trae_device_id(uid),
        "deviceBrand": trae_device_brand(),
        "osVersion": trae_os_version(),
        "deviceType": "windows",
        "cpu": "Intel",
    }


def _snake_uid_fusion_info(raw) -> dict:
    """将 iCubeAuthInfo.uidFusionInfo 转成 harness.dll 期望的 snake_case 结构。"""
    if not isinstance(raw, dict):
        return {}
    mapping = {
        "businessUid": "business_uid",
        "business_uid": "business_uid",
        "oldUid": "old_uid",
        "old_uid": "old_uid",
        "newUid": "new_uid",
        "new_uid": "new_uid",
        "businessStatus": "business_status",
        "business_status": "business_status",
        "fusionStatus": "fusion_status",
        "fusion_status": "fusion_status",
    }
    out = {}
    for k, v in raw.items():
        if v is None:
            continue
        target = mapping.get(k, k)
        out[target] = v
    return out


def _norm_win_path(p: str) -> str:
    import urllib.parse
    s = str(p or "").strip()
    if s.lower().startswith("file://"):
        s = urllib.parse.unquote(s[7:])
        if len(s) >= 3 and s[0] == "/" and s[2] == ":":
            s = s[1:]
    return os.path.normcase(os.path.normpath(s)) if s else ""


def _find_workspace_id(appdata_trae: str, workspace_path: str) -> str:
    import json
    target = _norm_win_path(workspace_path)
    if not target:
        return ""
    ws_root = os.path.join(appdata_trae, "User", "workspaceStorage")
    if not os.path.isdir(ws_root):
        return ""
    try:
        entries = sorted(os.listdir(ws_root))
    except OSError:
        return ""
    for name in entries:
        ws_json = os.path.join(ws_root, name, "workspace.json")
        if not os.path.isfile(ws_json):
            continue
        try:
            with open(ws_json, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            folder = data.get("folder") if isinstance(data, dict) else ""
            if folder and _norm_win_path(folder) == target:
                return name
        except Exception:
            continue
    return ""


def read_local_trae_identity(workspace_path=None, appdata_dir=None, install_dir=None) -> dict:
    """零硬编码读取本机 Trae CN 真实登录态、设备指纹、产品版本与工作区 ID。"""
    import json
    import platform

    appdata = appdata_dir or os.environ.get("APPDATA") or ""
    trae_data = os.path.join(appdata, "Trae CN") if appdata else ""
    storage_path = os.path.join(trae_data, "User", "globalStorage", "storage.json")
    tiny_path = os.path.join(trae_data, "aha", "TinyStorage")

    identity = {
        "user_id": "",
        "token": "",
        "name": "",
        "email": "",
        "scope": "marscode",
        "login_scope": "trae",
        "is_internal": False,
        "uid_fusion_info": {},
        "device_id": "",
        "install_id": "",
        "machine_id": "",
        "entitlement_identity": 0,
        "entitlement_identity_str": "",
        "app_version": "3.4.38",
        "vscode_version": "1.107.1",
        "build_time": "",
        "quality": "stable",
        "workspace_folder": str(workspace_path or "").strip(),
        "workspace_id": "",
        "os_name": "windows" if os.name == "nt" else platform.system().lower(),
        "os_version": trae_os_version(),
        "os_release": platform.release(),
        "arch": "x64",
    }

    decrypt_fn = None
    try:
        import trae_client as _tc
        decrypt_fn = getattr(_tc, "decrypt_icube_blob", None)
    except Exception:
        decrypt_fn = None

    # 1. storage.json: machineId + iCubeAuthInfo + iCubeServerData
    if storage_path and os.path.isfile(storage_path):
        try:
            with open(storage_path, "r", encoding="utf-8-sig") as f:
                st = json.load(f)
            if isinstance(st, dict):
                mid = str(st.get("telemetry.machineId") or "").strip()
                if mid:
                    identity["machine_id"] = mid
                raw_auth = st.get("iCubeAuthInfo://icube.cloudide")
                if raw_auth and callable(decrypt_fn):
                    dec = decrypt_fn(raw_auth)
                    if isinstance(dec, dict):
                        identity["user_id"] = str(dec.get("userId") or "").strip()
                        identity["token"] = str(dec.get("token") or "").strip()
                        acc = dec.get("account") if isinstance(dec.get("account"), dict) else {}
                        identity["name"] = str(acc.get("username") or acc.get("name") or "").strip()
                        identity["email"] = str(acc.get("email") or "").strip()
                        scope = str(acc.get("scope") or "marscode").strip()
                        identity["scope"] = scope
                        identity["login_scope"] = str(acc.get("loginScope") or "trae").strip()
                        identity["is_internal"] = (scope.lower() == "bytedance")
                        identity["uid_fusion_info"] = _snake_uid_fusion_info(dec.get("uidFusionInfo"))
                raw_srv = st.get("iCubeServerData://icube.cloudide")
                if isinstance(raw_srv, str) and raw_srv.strip():
                    try:
                        srv = json.loads(raw_srv)
                        ent = srv.get("entitlementInfo") if isinstance(srv, dict) else {}
                        if isinstance(ent, dict):
                            if ent.get("identity") is not None:
                                identity["entitlement_identity"] = ent.get("identity")
                            if ent.get("identityStr"):
                                identity["entitlement_identity_str"] = str(ent.get("identityStr")).strip()
                    except Exception:
                        pass
        except Exception:
            pass

    # 2. aha/TinyStorage: real device_id_str
    if tiny_path and os.path.isfile(tiny_path) and callable(decrypt_fn):
        try:
            with open(tiny_path, "r", encoding="utf-8-sig") as f:
                tiny = json.load(f)
            tsd = tiny.get("tiny_storage_data") if isinstance(tiny, dict) else {}
            if isinstance(tsd, dict) and tsd.get("aha.device.device_id"):
                dec_dev = decrypt_fn(tsd.get("aha.device.device_id"))
                if isinstance(dec_dev, dict):
                    did = str(dec_dev.get("device_id_str") or dec_dev.get("device_id") or "").strip()
                    iid = str(dec_dev.get("install_id_str") or dec_dev.get("install_id") or "").strip()
                    if did:
                        identity["device_id"] = did
                    if iid:
                        identity["install_id"] = iid
        except Exception:
            pass

    # 3. product.json: appVersion / version / date / quality
    try:
        import trae_client as _tc
        prod_candidates = _tc.cn_product_json_candidates(install_dir=install_dir)
    except Exception:
        prod_candidates = []
        if install_dir:
            prod_candidates.append(os.path.join(install_dir, "resources", "app", "product.json"))
        local_app = os.environ.get("LOCALAPPDATA") or ""
        if local_app:
            prod_candidates.append(os.path.join(local_app, "Programs", "Trae CN", "resources", "app", "product.json"))
        for pf in (os.environ.get("ProgramFiles") or "", os.environ.get("ProgramFiles(x86)") or ""):
            if pf:
                prod_candidates.append(os.path.join(pf, "Trae CN", "resources", "app", "product.json"))
    for ppath in prod_candidates:
        if os.path.isfile(ppath):
            try:
                with open(ppath, "r", encoding="utf-8-sig") as f:
                    prod = json.load(f)
                if isinstance(prod, dict):
                    if prod.get("appVersion"):
                        identity["app_version"] = str(prod["appVersion"]).strip()
                    if prod.get("version"):
                        identity["vscode_version"] = str(prod["version"]).strip()
                    if prod.get("date"):
                        identity["build_time"] = str(prod["date"]).strip()
                    if prod.get("quality"):
                        identity["quality"] = str(prod["quality"]).strip()
                    break
            except Exception:
                pass

    # 4. workspace_id for target workspace_path
    if workspace_path and trae_data:
        ws_id = _find_workspace_id(trae_data, workspace_path)
        if ws_id:
            identity["workspace_id"] = ws_id

    return identity


def build_aha_envelope(identity: dict, service: str, method: str, data: dict,
                       session_id: str = None, channel_id: str = None, req_id: str = None) -> dict:
    """按 Trae CN convertReqToRustPayload 结构构造零硬编码的 ahaIpc JSON-RPC 2.0 请求信封。"""
    import uuid

    ident = identity if isinstance(identity, dict) else {}
    sid = str(session_id or uuid.uuid4())
    cid = str(channel_id or uuid.uuid4())
    rid = str(req_id or f"{method}-{int(time.time() * 1000)}")

    uid = str(ident.get("user_id") or "")
    did = str(ident.get("device_id") or "")
    mid = str(ident.get("machine_id") or "")
    ws_folder = str(ident.get("workspace_folder") or "")
    ws_id = str(ident.get("workspace_id") or "")

    user_info = {
        "name": str(ident.get("name") or ""),
        "token": str(ident.get("token") or ""),
        "is_internal": bool(ident.get("is_internal")),
        "user_id": uid,
        "scope": str(ident.get("scope") or "marscode"),
        "loginScope": str(ident.get("login_scope") or "trae"),
        "email": str(ident.get("email") or ""),
    }
    if isinstance(ident.get("uid_fusion_info"), dict) and ident.get("uid_fusion_info"):
        user_info["uid_fusion_info"] = dict(ident["uid_fusion_info"])

    common_params = {
        "icube_uid": uid,
        "user_id": uid,
        "biz_user_id": uid,
        "user_is_login": bool(uid and ident.get("token")),
        "user_unique_id": did,
        "device_id": did,
        "machine_id": mid,
        "arch": str(ident.get("arch") or "x64"),
        "system": "win32" if os.name == "nt" else "linux",
        "scope": str(ident.get("scope") or "marscode"),
        "organization": "",
        "vscode_version": str(ident.get("vscode_version") or "1.107.1"),
        "tenant": "marscode",
        "region": "CN",
        "aiRegion": "CN",
        "quality": str(ident.get("quality") or "stable"),
        "build_time": str(ident.get("build_time") or ""),
        "window_id": 1,
        "window_type": "Agent",
        "workspace_id": ws_id,
        "app_version": str(ident.get("app_version") or "3.4.38"),
        "os_name": str(ident.get("os_name") or "windows"),
        "os_version": str(ident.get("os_version") or "Windows 11 Pro"),
        "os_release": str(ident.get("os_release") or ""),
        "platform": "electron",
        "identity": ident.get("entitlement_identity", 0),
        "identity_str": str(ident.get("entitlement_identity_str") or ""),
    }

    streamlined_common_params = {
        "user_id": uid,
        "device_id": did,
        "machine_id": mid,
        "app_version": common_params["app_version"],
        "region": "CN",
        "workspace_id": ws_id,
    }

    client_info = {
        "device_id": did,
        "connect_session_id": sid,
        "workspace_id": ws_id,
        "workspace_folder": ws_folder,
        "workspace_folders": [ws_folder] if ws_folder else [],
    }

    return {
        "jsonrpc": "2.0",
        "method": "request",
        "id": rid,
        "params": [
            {
                "packet_type": "request",
                "channel_id": cid,
                "session_id": sid,
                "params": {
                    "service": service,
                    "method": method,
                    "data": data if isinstance(data, dict) else {},
                    "user_info": user_info,
                    "common_params": common_params,
                    "streamlined_common_params": streamlined_common_params,
                    "client_info": client_info,
                },
            }
        ],
    }