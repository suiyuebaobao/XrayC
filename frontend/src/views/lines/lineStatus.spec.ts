// 防止把配置同步误报成实际可连接，并覆盖禁用、离线和缺失依赖。
import { describe, expect, it } from "vitest";
import { bindingAddresses, endpointAddress, lineConfigStatus } from "./lineStatus";
const entry = { enabled: true };
const exit = { enabled: true, exitResourceEnabled: true };
const node = { status: "healthy", healthStatus: "healthy" as const, configDirty: false, configSynced: true };
describe("line state", () => {
  it("labels synchronized configuration without claiming client connectivity", () => {
    expect(lineConfigStatus(true, entry, node, exit).label).toBe("已同步");
  });
  it("handles missing, disabled, offline and pending states", () => {
    expect(lineConfigStatus(true, entry, node).label).toBe("关联缺失");
    expect(lineConfigStatus(true, entry, node, { ...exit, enabled: false }).label).toBe("已停用");
    expect(lineConfigStatus(true, entry, { ...node, status: "offline" }, exit).label).toBe("节点离线");
    expect(lineConfigStatus(true, entry, { ...node, configDirty: true }, exit).label).toBe("待同步");
  });
  it("formats IPv6 and missing published addresses explicitly", () => {
    expect(endpointAddress("2001:db8::1", 443)).toBe("[2001:db8::1]:443");
    expect(endpointAddress("", 443)).toBe("地址未配置");
  });
});

describe("binding entry and exit addresses", () => {
  const hongKongEntry = { cdnEnabled: false, cdnHostname: "", listenHost: "203.0.113.10", listenPort: 42541 };
  it("uses each bound exit address while keeping the common Hong Kong entry separate", () => {
    for (const host of ["192.0.2.11", "192.0.2.12", "192.0.2.14", "192.0.2.15"]) {
      expect(bindingAddresses(hongKongEntry, { host, port: 41581, hostRedacted: false })).toEqual({
        entryAddress: "203.0.113.10:42541",
        exitAddress: `${host}:41581`,
      });
    }
  });
  it("keeps Hong Kong's own exit address and port when it serves both roles", () => {
    expect(bindingAddresses(hongKongEntry, { host: "203.0.113.10", port: 41581, hostRedacted: false })).toEqual({
      entryAddress: "203.0.113.10:42541",
      exitAddress: "203.0.113.10:41581",
    });
  });
  it("does not substitute the entry for a missing or hidden exit", () => {
    expect(bindingAddresses(hongKongEntry).exitAddress).toBe("出口地址未配置");
    expect(bindingAddresses(hongKongEntry, { host: "", port: 41581, hostRedacted: false }).exitAddress).toBe("出口地址未配置");
    expect(bindingAddresses(hongKongEntry, { host: "hidden", port: 41581, hostRedacted: true }).exitAddress).toBe("出口地址已隐藏");
    expect(bindingAddresses(hongKongEntry, { host: "192.0.2.11", port: 0, hostRedacted: false }).exitAddress).toBe("192.0.2.11（端口未配置）");
  });
});
