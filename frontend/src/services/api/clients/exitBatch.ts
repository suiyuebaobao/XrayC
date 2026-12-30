// 出口批量入库只提交一份完整请求，响应顺序与勾选顺序一致。
import { request } from '../http';
import { rustApiPaths } from '../paths';
import type { CreateExitEndpointPayload } from '../types';

export type BatchExitItem = Required<Omit<CreateExitEndpointPayload, 'exit_resource_id' | 'name'>> & {
  resource_name: string;
  region_code: string;
  provider_name: string;
  ownership: 'third_party' | 'self_hosted';
};

export type BatchExitResult = {
  created_count: number;
  endpoint_ids: string[];
  resource_ids: string[];
};

export const exitBatchApi = {
  async createExitEndpointsBatch(items: BatchExitItem[]) {
    if (!items.length || items.length > 100) throw new Error('每次请选择 1 至 100 条出口线路');
    const data = await request<BatchExitResult>(`${rustApiPaths.exitEndpoints}/batch`, {
      method: 'POST',
      body: JSON.stringify({ items }),
    });
    const valid = (ids: string[]) => Array.isArray(ids) && ids.length === items.length
      && new Set(ids).size === ids.length && ids.every((id) => typeof id === 'string' && id.length);
    if (data.created_count !== items.length || !valid(data.endpoint_ids) || !valid(data.resource_ids)) {
      throw new Error('批量结果与所选数量不符，请先刷新出口清单，避免重复提交。');
    }
    return data;
  },
};
