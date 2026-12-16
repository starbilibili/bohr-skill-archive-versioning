# 核对字段与重组

工单优先指定 target_tree_template。默认按项目、年份、角色、版本层和文件名分级。
可用 {project_id}/{year}/{data_type}/{version_tier}/{canonical_filename}。
命名模板只拼接字段，例如 {asset_id}_{stem}{ext}。缺证字段用 unknown。
行政说明中单独列出的保存期限、权限范围、交接单号作为整批默认值。文件正文或经引文核验的人工补录可为该文件指定例外。
伴随表以 file 或 relpath 精确定位文件，列名按 config 字典解析。
正文按“字段: 值”读取。人工补录用 manual_overlay，提供 reason 和可追溯的 quote。
quote_in_text 支持断行连字符和有序省略号。不得用参考文献或文件名冒充正文。
人工判断应复读上下文，程序无法证明自然语言蕴含关系。

执行 --dry-run 检查冲突隔离、旧版目录和引用闭环，再执行复制，最后运行 --rollback-verify。
恢复到工作区的 rollback_sandbox，核实路径、字节和空目录。原始模式保存在账本，恢复副本仍可写。
发现异常先保留现场；空间不足时释放另一区域的空间，换空工作区重跑。不要删除未核查的归档。
