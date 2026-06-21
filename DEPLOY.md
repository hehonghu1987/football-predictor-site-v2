# 正式部署说明

这个项目不要再用免费临时隧道做客户访问。正式运营需要：

1. 一个托管平台账号：推荐 Render、Railway，或者一台云服务器。
2. 一个域名：可以先不用买，平台会给默认域名；买域名后再绑定。
3. 一个长期数据库：当前是 SQLite，适合试运营；客户多后应迁到 Postgres。

## 推荐路线：Render

Render 适合先把 Flask 网站稳定跑起来。

部署参数：

- Build Command: `pip install -r requirements.txt`
- Start Command: `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120`
- Health Check Path: `/api/health`

上线后 Render 会给一个固定地址，例如：

```text
https://football-predictor-site.onrender.com
```

再把你自己的域名 CNAME 到 Render 即可。

## 域名

域名不是必须先买。你可以先用平台默认地址测试，确认没问题后再买域名。

如果要买，建议：

- 域名注册商：Cloudflare、腾讯云、阿里云、Namesilo 都可以。
- DNS 解析：优先用 Cloudflare，后续绑定和 HTTPS 更省心。

## 后续必须升级

当前会员、订单和历史记录存在本地 SQLite 文件中。正式客户多以后建议升级为：

- Postgres 数据库
- 正式支付接口
- 固定域名
- 自动备份
