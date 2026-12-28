# E4 TLS工程诊断：不计入16组合性能统计

首批在采样前的数据库权限验证中失败，0个性能样本，资源已回收。
独立诊断确认原生PostgreSQL客户端的TLS、CA和只读账号正常；AX降权程序继承HOME=/root，libpq默认检查/root/.postgresql/postgresql.crt时发生权限拒绝。
修复为UID1000拥有的0700私有HOME，未改/root权限、未降低verify-full、未扩大数据库网络授权。
最后一批真实TLS与SCRAM认证通过，服务端观察到预期出口10.244.2.6/32；私网5433和临时443路径均通过。443仅存在于已销毁的诊断Namespace，新性能批次仍只用原定5433。
所有诊断均无netem、无模型调用；Task、独立数据库、Gateway、临时模板和证书文件均已回收。
status=completed表示诊断程序结束，是否连接通过以connection字段为准，前两批连接未通过不能称为成功验收。
