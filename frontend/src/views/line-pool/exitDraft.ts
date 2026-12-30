// 创建和批量预览共享一个草稿格式，选择的行按原顺序发送，检测失败时不发送任何请求。
import type { ThirdPartyExitEndpointOutboundType as Protocol } from '@/services/api';
import type { BatchExitItem } from '@/services/api/clients/exitBatch';
import { defaultOutboundConfig, ensureNoHongKongHysteria, validateProtocolConfig } from '../exit-pools/exitPoolsPageHelpers';
import { configObject } from '../shared/exitProtocol';
import { formatJson } from './format';
import type { ParsedThirdPartyLine } from './importParser';

export function exitDraft(item?: ParsedThirdPartyLine) {
  return {
    name: item?.resourceName ?? '', region: item?.regionCode ?? '', provider: item?.providerName ?? '',
    protocol: item?.outboundType ?? 'vless' as Protocol, host: item?.host ?? '', port: item?.port ?? 443,
    outbound: item ? formatJson(item.outboundConfig) : defaultOutboundConfig('vless'),
    stream: item ? formatJson(item.streamConfig) : '{}',
    probe: item ? formatJson(item.probeConfig) : '{}',
    enabled: true, selected: true,
  };
}

export type ExitDraft = ReturnType<typeof exitDraft>;

export function toBatchItem(draft: ExitDraft, ownership: BatchExitItem['ownership'], provider = ''): BatchExitItem {
  if (!draft.name.trim() || !draft.host.trim()) throw new Error('请填写线路名称与地址');
  if (!Number.isInteger(draft.port) || draft.port < 1 || draft.port > 65535) throw new Error('端口必须为 1–65535');
  ensureNoHongKongHysteria(draft.protocol, draft.region);
  const outbound = configObject(draft.outbound, '连接配置');
  validateProtocolConfig(draft.protocol, outbound);
  return {
    resource_name: draft.name.trim(),
    region_code: draft.region.trim().toUpperCase(),
    provider_name: provider.trim() || draft.provider.trim(),
    ownership, outbound_type: draft.protocol, host: draft.host.trim(), port: draft.port,
    outbound_config: outbound,
    stream_config: configObject(draft.stream, '传输配置'),
    probe_config: configObject(draft.probe, '探测配置'),
    enabled: draft.enabled,
  };
}

export function selectedItems(rows: ExitDraft[], ownership: BatchExitItem['ownership'], provider: string) {
  const selected = rows.filter((row) => row.selected);
  if (!selected.length || selected.length > 100) throw new Error('每次请选择 1 至 100 条线路。');
  return selected.map((row, index) => {
    try { return toBatchItem(row, ownership, provider); }
    catch (error) { throw new Error(`已选第 ${index + 1} 条（${row.name || '未命名'}） · ${error instanceof Error ? error.message : '请检查线路配置'}`); }
  });
}

export async function saveSingleExit(item: BatchExitItem, resource: { value: string }, api: typeof import('@/services/api').apiClient) {
  const { resource_name: name, region_code, provider_name, ownership, ...endpoint } = item;
  const owner = { name, region_code, provider_name, ownership, enabled: item.enabled };
  if (!resource.value) resource.value = await api.createExitResource(owner);
  else await api.updateExitResource(resource.value, owner);
  return await api.createExitEndpoint({ exit_resource_id: resource.value, name, ...endpoint });
}
