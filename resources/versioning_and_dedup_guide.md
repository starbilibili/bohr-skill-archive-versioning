# 判重与版本裁决

先按字节 SHA-256 聚类。原件和压缩成员各自判重。优先非备份路径，再看行政主本、高版本、浅路径和字典序。
主本保留实体，identical_duplicate 通过 canonical_ref 指向实体，原路径仍入清单。
行政说明用“主本: 相对路径”和“新路径 supersedes 旧路径”，正文可写“Supersedes: 旧路径”。
不唯一的裸文件名必须换成完整路径。登记别名可用于检索，不能单独证明相同内容。

supersedes 表示正式替代。derived_revision 表示有版本号和共同内容或标识的修订，不能据此推定正式替代。
companion_supplement 表示关联资料。name_collision_distinct_content 要求隔离同名异质件。
ambiguous_version 保存矛盾证据并隔离。归档时主稿的现行身份与隔离位置可以并存。
Kahn 排序检查替代和修订边，发现环须核实证据并重写规划。
检查 version_and_tx_log.csv 中 DIFF 的 before、after 和 signals，逐项核实数值与否定词。
