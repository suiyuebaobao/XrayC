// 出口批量解析、协议表单和提交回归。只使用保留地址及临时生成的测试值。
import { describe, expect, it, vi } from 'vitest';
import { apiClient } from '@/services/api';
import { changeSecurity, configObject, fieldIssue, protocolFields, readField, updateField } from '../shared/exitProtocol';
import { exitDraft, selectedItems, saveSingleExit, toBatchItem } from './exitDraft';
import { parseThirdPartyLines } from './importParser';

const sample = `proxies:
  - name: 日本一
    type: vless
    server: upstream.example.test
    port: 443
    uuid: 00000000-0000-4000-8000-000000000010
    reality-opts:
      public-key: ${'x'.repeat(43)}
      short-id: 0012
    tls: true
    servername: edge.example.test
    network: tcp
  - {name: 新加坡二, type: socks5, server: 192.0.2.31, port: 1080}
  - {name: 香港三, type: hy2, server: 198.51.100.5, port: 443, password: 001234}
proxy-groups:
  - {name: group, type: select, proxies: [日本一, 新加坡二]}
rules: ["MATCH,group"]`;

describe('local multi-line import', () => {
  it('recognizes a full Clash document, preserving nested, quoted and leading-zero values', () => {
    const { lines, errors } = parseThirdPartyLines(sample);
    expect(errors).toEqual([]);
    expect(lines).toHaveLength(3);
    expect(lines[0].outboundConfig).toMatchObject({ security: 'reality', server_name: 'edge.example.test', short_id: '0012' });
    expect(lines[0].streamConfig).toEqual({ network: 'tcp' });
    expect(lines[1].streamConfig).toEqual({});
    expect(lines[2].outboundConfig.password).toEqual('001234');
  });

  it('recognizes each supported URI and retains URI-encoded secrets', () => {
    const input = [
      'vless://00000000-0000-4000-8000-000000000011@192.0.2.11:443?security=none#JP',
      'hy2://one%3B@192.0.2.12:443?sni=one.example.test#SG',
      'trojan://two%2C@192.0.2.13:9443?sni=two.example.test#TW',
      'socks5://192.0.2.14:1080#US',
      'http://192.0.2.15:3128#HK',
      'ss://' + btoa('aes-128-gcm:test') + '@192.0.2.16:9000#JP',
    ].join('\n');
    const rows = parseThirdPartyLines(input).lines.map(exitDraft);
    expect(rows.map((row) => row.protocol)).toEqual(['vless', 'hysteria', 'trojan', 'socks', 'http', 'shadowsocks']);
    const batch = selectedItems(rows, 'self_hosted', 'service');
    expect(batch[1].outbound_config.password).toBe('one;');
    expect(batch[2].outbound_config.password).toBe('two,');
    expect(batch[5].outbound_config).toEqual({ method: 'aes-128-gcm', password: 'test' });
  });

  it('rejects YAML aliases and oversized text without echoing the input', () => {
    for (const input of [
      'proxies:\n  - &abc {name: protected, server: 192.0.2.24, type: socks5, port: 1000}\n  - *abc',
      'proxies: [protected',
      'protected'.repeat(70_000),
    ]) {
      const res = parseThirdPartyLines(input);
      expect(res.lines).toEqual([]);
      expect(res.errors.length).toBeGreaterThan(0);
      expect(res.errors.join('')).not.toContain('protected');
    }
  });

  it('filters first, keeps display edits and applies provider to selected entries only', () => {
    const rows = parseThirdPartyLines(sample).lines.map(exitDraft);
    expect(() => selectedItems(rows, 'third_party', '')).toThrow('第 3 条');
    rows[2].selected = false;
    rows[0].name = 'modified'; rows[1].region = 'tw';
    const items = selectedItems(rows, 'third_party', 'provider');
    expect(items).toHaveLength(2);
    expect(items[0]).toMatchObject({ resource_name: 'modified', provider_name: 'provider', ownership: 'third_party' });
    expect(items[1]).toMatchObject({ region_code: 'TW', provider_name: 'provider' });
    expect(() => selectedItems([], 'third_party', '')).toThrow('100');
    expect(() => selectedItems(Array(101).fill(rows[0]), 'third_party', '')).toThrow('100');
  });
});

describe('structured protocol fields', () => {
  it('round trips aliases without losing advanced entries', () => {
    const raw = JSON.stringify({ id: 'legacy', sni: 'old.example.test', security: 'reality', port: 44, nested: { ok: true } });
    expect(readField(configObject(raw, 'test'), 'uuid')).toBe('legacy');
    const changed = configObject(updateField(raw, 'server_name', 'next.example.test'), 'test');
    expect(changed).toEqual({ id: 'legacy', server_name: 'next.example.test', security: 'reality', port: 44, nested: { ok: true } });
    expect(() => updateField('{"partial":', 'password', 'value')).toThrow('JSON');
    expect(() => changeSecurity('{"partial":', 'tls')).toThrow('JSON');
  });

  it('removes Reality-only values on switching to TLS and keeps generated local keys out of normal inputs', () => {
    const row = exitDraft(parseThirdPartyLines(sample).lines[0]);
    row.outbound = changeSecurity(row.outbound, 'tls');
    const item = toBatchItem(row, 'third_party');
    expect(item.outbound_config.security).toEqual('tls');
    expect(item.outbound_config).not.toHaveProperty('public_key');
    expect(protocolFields('vless', 'reality', true).map((field) => field.key)).not.toContain('public_key');
    expect(protocolFields('vless', 'none').map((field) => field.key)).toEqual(['uuid']);
  });

  it('returns format hints and refuses invalid credential pairs', () => {
    const fields = protocolFields('vless', 'reality');
    for (const key of ['uuid', 'server_name', 'public_key', 'short_id']) {
      const field = fields.find((f) => f.key === key)!;
      expect(fieldIssue(field, { [key]: 'bad text' }, 'vless')).not.toEqual('');
    }
    const row = exitDraft(parseThirdPartyLines(sample).lines[1]);
    row.outbound = updateField(row.outbound, 'username', 'one');
    expect(() => toBatchItem(row, 'third_party')).toThrow('同时');
    row.outbound = updateField(row.outbound, 'password', 'two');
    row.probe = '{"enabled":true}';
    expect(toBatchItem(row, 'third_party').probe_config).toEqual({ enabled: true });
  });

  it('reuses the partial resource when a single endpoint request failed', async () => {
    const api = {
      createExitResource: vi.fn().mockResolvedValue('r'),
      updateExitResource: vi.fn().mockResolvedValue(undefined),
      createExitEndpoint: vi.fn().mockRejectedValueOnce(new Error('failed')).mockResolvedValueOnce('e'),
    };
    const item = toBatchItem(exitDraft(parseThirdPartyLines(sample).lines[1]), 'self_hosted');
    const id = { value: '' };
    await expect(saveSingleExit(item, id, api as unknown as typeof apiClient)).rejects.toThrow('failed');
    await expect(saveSingleExit(item, id, api as unknown as typeof apiClient)).resolves.toEqual('e');
    expect(api.createExitResource).toHaveBeenCalledOnce();
    expect(api.updateExitResource).toHaveBeenCalledOnce();
  });
});
