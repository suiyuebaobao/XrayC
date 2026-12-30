// 运维操作只发送有意修改的字段，不把预览、测试或已配置标志当作凭据。
import { request } from '../http';
import { rustApiPaths } from '../paths';

export type AlertPreview = {
  enabled: boolean;
  channel: 'telegram' | 'webhook';
  telegram_chat_id: string;
  telegram_bot_token_configured: boolean;
  webhook_url_configured: boolean;
};
export type AlertInput = Partial<Pick<AlertPreview, 'enabled' | 'channel' | 'telegram_chat_id'>> & {
  telegram_bot_token?: string; webhook_url?: string;
  clear_telegram_bot_token?: boolean; clear_webhook_url?: boolean;
};

const endpoint = rustApiPaths.accessOperationsSettings;
type AlertResponse = { alert_notification: AlertPreview };
type Switched = { switched_entry_count: number; switched_line_count: number; to_domain: string };
export const maintenanceApi = {
  async switchDomain(node: string, from: string, to: string) {
    return request<Switched>(rustApiPaths.accessNodes + '/' + encodeURIComponent(node) + '/domains/switch', {
      method: 'POST', body: JSON.stringify({ from_domain_id: from, to_domain_id: to }),
    });
  },
  async readAlerts() {
    const result = await request<AlertResponse>(endpoint);
    if (!result.alert_notification) throw new Error('当前后端不支持主动告警');
    return result.alert_notification;
  },
  async saveAlerts(alert_notification: AlertInput) {
    return (await request<AlertResponse>(endpoint, {
      method: 'PUT', body: JSON.stringify({ alert_notification }),
    })).alert_notification;
  },
  testAlerts(alert_notification: AlertInput) {
    return request<{ sent: boolean; channel: string }>('/api/admin/access-operations/alert-test', {
      method: 'POST', body: JSON.stringify({ alert_notification }),
    });
  },
};
