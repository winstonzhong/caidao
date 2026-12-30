#!/usr/bin/env python3
"""
docker-mailserver 客户端工具
支持：发送、接收、标记已读、删除、移动邮件
"""

import smtplib
import imaplib
import email
import ssl
import mimetypes
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.message import EmailMessage
from email.header import decode_header
from email.utils import formatdate
from html import unescape as _html_unescape
from pathlib import Path

import yaml

CAIDAO_CONFIG_DIR = Path(__file__).resolve().parent / 'caidao_config'
# print('CAIDAO_CONFIG_DIR', CAIDAO_CONFIG_DIR)

with open(f"{CAIDAO_CONFIG_DIR}/email.yml", "r", encoding="utf-8") as f:
    email_config = yaml.load(f.read(), yaml.Loader)

EMAIL_SERVER = "mail.j1.sale"

# 单封邮件附件总大小上限（20MB）——超过 SMTP 服务端单封邮件限制会被拒收
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024


class MailError(Exception):
    """邮件操作异常（发送失败 / 附件非法 / IMAP 错误）"""

    pass


class MailClient:
    """邮件客户端"""

    def __init__(self, username, password, server=EMAIL_SERVER, smtp_port=587):
        """
        初始化
        :param server: 邮件服务器地址 (如 'mail.j1.sale')
        :param username: 邮箱账号
        :param password: 密码
        :param smtp_port: SMTP端口 (465=SSL, 587=STARTTLS)
        """
        self.server = server
        self.username = username
        self.password = password
        self.smtp_port = smtp_port
        self.ctx = ssl._create_unverified_context()

    # ==================== 发送邮件 ====================

    def send_text(self, to_addr, subject, body):
        """
        发送纯文本邮件
        :param to_addr: 收件人地址
        :param subject: 主题
        :param body: 正文
        :return: 是否成功
        """
        try:
            msg = MIMEMultipart()
            msg['From'] = self.username
            msg['To'] = to_addr
            msg['Subject'] = subject
            msg.attach(MIMEText(body, 'plain', 'utf-8'))

            self._smtp_send(msg)

            print(f"✅ 发送成功 -> {to_addr}")
            return True

        except Exception as e:
            print(f"❌ 发送失败: {e}")
            return False

    def send_html(self, to_addr, subject, html_body, text_body=None):
        """
        发送 HTML 邮件
        :param to_addr: 收件人地址
        :param subject: 主题
        :param html_body: HTML 正文
        :param text_body: 纯文本正文（可选）
        :return: 是否成功
        """
        try:
            msg = MIMEMultipart('alternative')
            msg['From'] = self.username
            msg['To'] = to_addr
            msg['Subject'] = subject

            # 纯文本版本
            if text_body:
                msg.attach(MIMEText(text_body, 'plain', 'utf-8'))

            # HTML 版本
            msg.attach(MIMEText(html_body, 'html', 'utf-8'))

            self._smtp_send(msg)

            print(f"✅ HTML 邮件发送成功 -> {to_addr}")
            return True

        except Exception as e:
            print(f"❌ 发送失败: {e}")
            return False

    # ==================== 带附件发送（公用库入口） ====================

    def _smtp_send(self, msg, to_addrs=None, timeout=30):
        """
        SMTP 发送（按端口自动选择 SSL / STARTTLS）
        :param msg: EmailMessage 对象
        :param to_addrs: 信封收件人列表（含 Bcc）；None 表示用邮件头里的收件人
        :param timeout: 连接/读写超时（秒）
        :raises MailError: 发送失败
        """
        try:
            if self.smtp_port == 465:
                # SSL 直连
                with smtplib.SMTP_SSL(self.server, 465, context=self.ctx, timeout=timeout) as server:
                    server.login(self.username, self.password)
                    if to_addrs:
                        server.send_message(msg, to_addrs=to_addrs)
                    else:
                        server.send_message(msg)
            else:
                # STARTTLS (587端口)
                with smtplib.SMTP(self.server, self.smtp_port, timeout=timeout) as server:
                    server.starttls(context=self.ctx)
                    server.login(self.username, self.password)
                    if to_addrs:
                        server.send_message(msg, to_addrs=to_addrs)
                    else:
                        server.send_message(msg)
        except Exception as e:
            raise MailError("SMTP 发送失败 (%s -> %s): %s" % (self.username, msg.get('To', ''), e)) from e

    @staticmethod
    def _normalize_attachments(attachments):
        """
        把附件入参规整成 [(Path, 显示名), ...]
        支持写法：'path' / ('path', '显示名') / {'path': ..., 'name': ...}
        :raises MailError: 类型非法
        """
        result = []
        if not attachments:
            return result
        for item in attachments:
            path = None
            name = None
            if isinstance(item, dict):
                path = item.get('path') or item.get('file')
                name = item.get('name') or item.get('filename')
            elif isinstance(item, (str, Path)):
                path = item
            elif isinstance(item, (tuple, list)):
                if len(item) == 1:
                    path = item[0]
                elif len(item) >= 2:
                    path, name = item[0], item[1]
                else:
                    raise MailError("附件格式非法: %r" % (item,))
            else:
                raise MailError("不支持的附件类型: %s" % type(item).__name__)
            if not path:
                raise MailError("附件缺少路径: %r" % (item,))
            p = Path(path)
            if not name:
                name = p.name
            # 显示名只保留文件名部分，避免目录分隔符
            name = str(name).replace('\\', '/').split('/')[-1].strip()
            if not name:
                raise MailError("附件显示名为空: %r" % (item,))
            result.append((p, name))
        return result

    @staticmethod
    def _html_to_text(html_body):
        """HTML -> 纯文本（用于只给 HTML 正文时补一个 text/plain 回落）"""
        import re
        text = re.sub(r'<br\s*/?>', '\n', html_body, flags=re.IGNORECASE)
        text = re.sub(r'</p\s*>', '\n\n', text, flags=re.IGNORECASE)
        text = re.sub(r'<[^>]+>', '', text)
        return _html_unescape(text).strip()

    def build_message(self, to_addr, subject, body=None, html_body=None,
                      attachments=None, cc=None, bcc=None,
                      max_total_bytes=MAX_ATTACHMENT_BYTES, skip_missing=False):
        """
        构建（但不发送）带附件的邮件消息
        :param to_addr: 收件人（字符串或列表）
        :param subject: 主题
        :param body: 纯文本正文（可选）
        :param html_body: HTML 正文（可选）
        :param attachments: [(路径, 显示名), ...] 或 [路径, ...]
        :param cc/bcc: 抄送/密送
        :param max_total_bytes: 附件总大小上限
        :param skip_missing: True 时跳过不存在的附件而不是报错
        :return: (msg, stats, envelope_recipients)
                 stats = [{'path', 'name', 'bytes'}, ...]
        :raises MailError: 参数或附件非法
        """
        to_list = [to_addr] if isinstance(to_addr, str) else list(to_addr)
        cc_list = [cc] if isinstance(cc, str) else list(cc or [])
        bcc_list = [bcc] if isinstance(bcc, str) else list(bcc or [])
        for addr in to_list + cc_list + bcc_list:
            if '@' not in str(addr):
                raise MailError("非法邮箱地址: %r" % (addr,))

        items = self._normalize_attachments(attachments)
        prepared = []
        stats = []
        total = 0
        for p, name in items:
            if not p.exists():
                if skip_missing:
                    continue
                raise MailError("附件不存在: %s" % p)
            if not p.is_file():
                raise MailError("附件不是普通文件: %s" % p)
            size = p.stat().st_size
            total += size
            prepared.append((p, name, size))
            stats.append({'path': str(p), 'name': name, 'bytes': size})
        if total > max_total_bytes:
            raise MailError("附件总大小 %d 字节，超过上限 %d 字节" % (total, max_total_bytes))

        msg = EmailMessage()
        msg['From'] = self.username
        msg['To'] = ', '.join(to_list)
        if cc_list:
            msg['Cc'] = ', '.join(cc_list)
        msg['Subject'] = subject
        msg['Date'] = formatdate(localtime=True)

        plain = body
        if html_body and plain is None:
            plain = self._html_to_text(html_body)
        msg.set_content(plain if plain else ' ')
        if html_body:
            msg.add_alternative(html_body, subtype='html')

        for p, name, _size in prepared:
            ctype, _ = mimetypes.guess_type(name)
            maintype, _, subtype = (ctype or 'application/octet-stream').partition('/')
            subtype = subtype or ('plain' if maintype == 'text' else 'octet-stream')
            data = p.read_bytes()
            if maintype == 'text':
                # 文本类按 utf-8 声明 charset，保证中文附件不乱码（非 utf-8 文件按字节发）
                try:
                    text = data.decode('utf-8')
                except UnicodeDecodeError:
                    msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
                else:
                    # str 走 set_text_content：maintype 固定 text，不能传
                    msg.add_attachment(text, subtype=subtype,
                                       filename=name, charset='utf-8')
            else:
                msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)

        envelope = to_list + cc_list + bcc_list
        return msg, stats, envelope

    def send_with_attachments(self, to_addr, subject, body=None, html_body=None,
                              attachments=None, cc=None, bcc=None,
                              max_total_bytes=MAX_ATTACHMENT_BYTES, skip_missing=False,
                              timeout=30):
        """
        发送带附件的邮件（multipart/mixed；纯文本 + HTML 双正文）
        :param to_addr: 收件人（字符串或列表）
        :param subject: 主题
        :param body: 纯文本正文
        :param html_body: HTML 正文（可选）
        :param attachments: [(路径, 显示名), ...] 或 [路径, ...]
        :param cc/bcc: 抄送/密送
        :return: {'from', 'to', 'cc', 'bcc', 'subject', 'attachments', 'total_bytes'}
        :raises MailError: 发送失败（不静默吞异常）
        """
        msg, stats, envelope = self.build_message(
            to_addr=to_addr, subject=subject, body=body, html_body=html_body,
            attachments=attachments, cc=cc, bcc=bcc,
            max_total_bytes=max_total_bytes, skip_missing=skip_missing)
        self._smtp_send(msg, to_addrs=envelope, timeout=timeout)
        return {
            'from': self.username,
            'to': to_addr if isinstance(to_addr, str) else list(to_addr),
            'cc': cc or [],
            'bcc': bcc or [],
            'subject': subject,
            'attachments': stats,
            'total_bytes': sum(s['bytes'] for s in stats),
        }

    # ==================== IMAP 连接管理 ====================
    # ==================== IMAP 连接管理 ====================

    def _imap_connect(self):
        """连接 IMAP 服务器"""
        mail = imaplib.IMAP4_SSL(self.server, 993, ssl_context=self.ctx)
        mail.login(self.username, self.password)
        return mail

    # ==================== 收件箱操作 ====================

    def list_unread(self, folder='inbox', limit=10):
        """
        列出未读邮件
        :param folder: 文件夹名
        :param limit: 最多返回数量
        :return: 邮件列表 [(id, subject, from, date), ...]
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            status, messages = mail.search(None, 'UNSEEN')
            email_ids = messages[0].split()

            results = []
            for eid in email_ids[-limit:]:
                _, msg_data = mail.fetch(eid, '(RFC822)')
                msg = email.message_from_bytes(msg_data[0][1])

                subject = self._decode_header(msg['subject'])
                from_addr = self._decode_header(msg['from'])
                date = msg['date']

                results.append({
                    'id': eid.decode(),
                    'subject': subject,
                    'from': from_addr,
                    'date': date
                })

            print(f"📧 未读邮件: {len(results)} 封")
            for item in results:
                print(f"  [{item['id']}] {item['subject']} | From: {item['from']}")

            return results

        finally:
            mail.close()
            mail.logout()

    def list_all(self, folder='inbox', limit=20):
        """
        列出所有邮件
        :param folder: 文件夹名
        :param limit: 最多返回数量
        :return: 邮件列表
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            status, messages = mail.search(None, 'ALL')
            email_ids = messages[0].split()

            results = []
            for eid in email_ids[-limit:]:
                _, msg_data = mail.fetch(eid, '(RFC822)')
                msg = email.message_from_bytes(msg_data[0][1])

                # 检查是否已读
                _, flags = mail.fetch(eid, '(FLAGS)')
                is_read = b'\\Seen' in flags[0]

                results.append({
                    'id': eid.decode(),
                    'subject': self._decode_header(msg['subject']),
                    'from': self._decode_header(msg['from']),
                    'date': msg['date'],
                    'read': is_read
                })

            print(f"📧 共 {len(results)} 封邮件:")
            for item in results:
                status = '✓' if item['read'] else '✗'
                print(f"  [{status}] [{item['id']}] {item['subject']}")

            return results

        finally:
            mail.close()
            mail.logout()

    def get_email_content(self, email_id, folder='inbox'):
        """
        获取邮件详细内容
        :param email_id: 邮件 ID
        :param folder: 文件夹名
        :return: 邮件内容字典
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            # 确保 email_id 是字符串
            if isinstance(email_id, int):
                email_id = str(email_id)
            _, msg_data = mail.fetch(email_id, '(RFC822)')
            msg = email.message_from_bytes(msg_data[0][1])

            # 提取正文
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    content_type = part.get_content_type()
                    if content_type == "text/plain":
                        body = part.get_payload(decode=True).decode('utf-8', errors='ignore')
                        break
            else:
                body = msg.get_payload(decode=True).decode('utf-8', errors='ignore')

            return {
                'id': email_id,
                'subject': self._decode_header(msg['subject']),
                'from': self._decode_header(msg['from']),
                'to': self._decode_header(msg['to']),
                'date': msg['date'],
                'body': body
            }

        finally:
            mail.close()
            mail.logout()

    @staticmethod
    def _extract_body(msg):
        """解析邮件正文：优先 text/plain，其次 text/html（附件不计入正文）"""
        text = ''
        html_body = ''
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_maintype() == 'multipart':
                    continue
                if part.get_filename():
                    continue
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or 'utf-8'
                try:
                    content = payload.decode(charset, errors='ignore')
                except LookupError:
                    content = payload.decode('utf-8', errors='ignore')
                ctype = part.get_content_type()
                if ctype == 'text/plain' and not text:
                    text = content
                elif ctype == 'text/html' and not html_body:
                    html_body = content
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or 'utf-8'
                try:
                    text = payload.decode(charset, errors='ignore')
                except LookupError:
                    text = payload.decode('utf-8', errors='ignore')
        return text, html_body

    @staticmethod
    def _raw_from_fetch(msg_data):
        """从 fetch 返回值里取出原始字节"""
        for part in msg_data:
            if isinstance(part, tuple) and len(part) > 1 and isinstance(part[1], (bytes, bytearray)):
                return bytes(part[1])
        return b''

    def fetch_unread(self, folder='inbox', limit=10, mark_read=False, with_body=True):
        """
        读取未读邮件（无 print 副作用）
        用 BODY.PEEK[] 取信，默认不会把邮件改成已读；mark_read=True 时才标记已读
        :param folder: 文件夹（默认 inbox）
        :param limit: 最多返回数量（取最新 N 封）
        :param mark_read: 读取后是否标记为已读
        :param with_body: 是否解析正文
        :return: [{'id','subject','from','to','date','body','body_html','attachments'}, ...]
        :raises MailError: IMAP 操作失败
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            status, messages = mail.search(None, 'UNSEEN')
            email_ids = messages[0].split() if (status == 'OK' and messages) else []
            ids = email_ids[-limit:] if limit else email_ids
            results = []
            for eid in ids:
                _, msg_data = mail.fetch(eid, '(BODY.PEEK[])')
                raw = self._raw_from_fetch(msg_data)
                msg = email.message_from_bytes(raw)
                item = {
                    'id': eid.decode(),
                    'subject': self._decode_header(msg['subject']),
                    'from': self._decode_header(msg['from']),
                    'to': self._decode_header(msg['to']),
                    'date': msg['date'],
                }
                if with_body:
                    body, body_html = self._extract_body(msg)
                    item['body'] = body
                    item['body_html'] = body_html
                    item['attachments'] = [p.get_filename() for p in msg.walk() if p.get_filename()]
                results.append(item)
            if mark_read:
                for item in results:
                    mail.store(item['id'], '+FLAGS', '\\Seen')
            return results
        except Exception as e:
            raise MailError("读取未读邮件失败: %s" % e) from e
        finally:
            for closer in (mail.close, mail.logout):
                try:
                    closer()
                except Exception:
                    pass

    # ==================== 邮件处理 ====================

    def mark_as_read(self, email_id, folder='inbox'):
        """
        标记邮件为已读
        :param email_id: 邮件 ID
        :param folder: 文件夹名
        :return: 是否成功
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            if isinstance(email_id, int):
                email_id = str(email_id)
            mail.store(email_id, '+FLAGS', '\\Seen')
            print(f"✅ 已标记为已读: {email_id}")
            return True
        except Exception as e:
            print(f"❌ 标记失败: {e}")
            return False
        finally:
            mail.close()
            mail.logout()

    def mark_as_unread(self, email_id, folder='inbox'):
        """
        标记邮件为未读
        :param email_id: 邮件 ID
        :param folder: 文件夹名
        :return: 是否成功
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            if isinstance(email_id, int):
                email_id = str(email_id)
            mail.store(email_id, '-FLAGS', '\\Seen')
            print(f"✅ 已标记为未读: {email_id}")
            return True
        except Exception as e:
            print(f"❌ 标记失败: {e}")
            return False
        finally:
            mail.close()
            mail.logout()

    def delete_email(self, email_id, folder='inbox'):
        """
        删除邮件
        :param email_id: 邮件 ID
        :param folder: 文件夹名
        :return: 是否成功
        """
        mail = self._imap_connect()
        try:
            mail.select(folder)
            if isinstance(email_id, int):
                email_id = str(email_id)
            mail.store(email_id, '+FLAGS', '\\Deleted')
            mail.expunge()
            print(f"✅ 已删除: {email_id}")
            return True
        except Exception as e:
            print(f"❌ 删除失败: {e}")
            return False
        finally:
            mail.close()
            mail.logout()

    def move_to_folder(self, email_id, target_folder, source_folder='inbox'):
        """
        移动邮件到指定文件夹
        :param email_id: 邮件 ID
        :param target_folder: 目标文件夹
        :param source_folder: 源文件夹
        :return: 是否成功
        """
        mail = self._imap_connect()
        try:
            mail.select(source_folder)

            if isinstance(email_id, int):
                email_id = str(email_id)

            # 创建目标文件夹（如果不存在）
            mail.create(target_folder)

            # 复制到目标
            mail.copy(email_id, target_folder)

            # 删除原邮件
            mail.store(email_id, '+FLAGS', '\\Deleted')
            mail.expunge()

            print(f"✅ 已移动到 {target_folder}: {email_id}")
            return True
        except Exception as e:
            print(f"❌ 移动失败: {e}")
            return False
        finally:
            mail.close()
            mail.logout()

    # ==================== 文件夹管理 ====================

    def list_folders(self):
        """列出所有文件夹"""
        mail = self._imap_connect()
        try:
            _, folders = mail.list()
            results = []
            for folder in folders:
                # 解析文件夹名
                parts = folder.decode().split(' "/" ')
                if len(parts) == 2:
                    results.append(parts[1].strip('"'))

            print(f"📁 文件夹: {', '.join(results)}")
            return results
        finally:
            mail.logout()

    def create_folder(self, folder_name):
        """创建文件夹"""
        mail = self._imap_connect()
        try:
            mail.create(folder_name)
            print(f"✅ 创建文件夹: {folder_name}")
            return True
        except Exception as e:
            print(f"❌ 创建失败: {e}")
            return False
        finally:
            mail.logout()

    # ==================== 工具方法 ====================

    def _decode_header(self, header):
        """解码邮件头"""
        if not header:
            return ""
        try:
            decoded, charset = decode_header(header)[0]
            if isinstance(decoded, bytes):
                return decoded.decode(charset or 'utf-8', errors='ignore')
            return decoded
        except:
            return str(header)


# ==================== 测试代码 ====================

if __name__ == "__main__":
    pass
    # 测试配置
    # SERVER = "mail.j1.sale"
    # USERNAME = "test@j1.sale"
    # PASSWORD = "xxx"
    #
    # 初始化客户端（使用域名连接，587端口STARTTLS）
    client = MailClient(email_config['user_1']['username'], email_config['user_1']['password'])
    client.send_text(
        to_addr="liqiang239@qq.com",
        subject="测试邮件 - 文本",
        body="这是一封测试邮件，来自 Python MailClient。"
    )
    # l = client.list_all(limit=5)
    # print("=" * 50)
    # print("测试 1: 发送文本邮件")
    # print("=" * 50)
    # client.send_text(
    #     to_addr="liqiang239@qq.com",
    #     subject="测试邮件 - 文本",
    #     body="这是一封测试邮件，来自 Python MailClient。"
    # )
    #
    # print("\n" + "=" * 50)
    # print("测试 2: 发送 HTML 邮件")
    # print("=" * 50)
    # client.send_html(
    #     to_addr="liqiang239@qq.com",
    #     subject="测试邮件 - HTML",
    #     html_body="<h2>测试邮件</h2><p>这是一封 <b>HTML</b> 测试邮件。</p>",
    #     text_body="这是一封 HTML 测试邮件的纯文本版本。"
    # )
    #
    # print("\n" + "=" * 50)
    # print("测试 3: 列出未读邮件")
    # print("=" * 50)
    # unread = client.list_unread(limit=5)
    #
    # print("\n" + "=" * 50)
    # print("测试 4: 列出所有邮件")
    # print("=" * 50)
    # all_mails = client.list_all(limit=5)
    #
    # # 如果有未读邮件，测试标记已读
    # if unread:
    #     first_id = unread[0]['id']
    #
    #     print("\n" + "=" * 50)
    #     print(f"测试 5: 标记邮件 {first_id} 为已读")
    #     print("=" * 50)
    #     client.mark_as_read(first_id)
    #
    #     # 创建已处理文件夹并移动
    #     print("\n" + "=" * 50)
    #     print("测试 6: 创建 'Processed' 文件夹")
    #     print("=" * 50)
    #     client.create_folder("Processed")
    #
    #     print("\n" + "=" * 50)
    #     print(f"测试 7: 移动邮件 {first_id} 到 Processed")
    #     print("=" * 50)
    #     client.move_to_folder(first_id, "Processed")
    #
    # print("\n" + "=" * 50)
    # print("测试 8: 列出所有文件夹")
    # print("=" * 50)
    # client.list_folders()
    #
    # print("\n" + "=" * 50)
    # print("所有测试完成！")
    # print("=" * 50)
