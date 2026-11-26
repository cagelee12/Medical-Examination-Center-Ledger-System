<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<!--
  覆盖 Qt 标准按钮的中文措辞。

  为什么需要它：QMessageBox 的 Yes / No / OK 由 Qt 的 QPlatformTheme 提供，
  英文界面跑出来就是 "Yes / No"，中文界面是"是 / 否"——两种都不够正式。
  这里统一成"确认 / 取消 / 确定 / 关闭"。

  为什么不改成自绘对话框：系统里 80 多处 QMessageBox 调用，改成自定义控件
  要连带改几十处测试的 mock，风险远大于收益。翻译文件只在显示层生效，
  逻辑与测试断言都不受影响。

  改完用 pyside6-lrelease 编译：
      .venv/Scripts/pyside6-lrelease.exe assets/ui_zh_CN.ts -qm assets/ui_zh_CN.qm
-->
<TS version="2.1" language="zh_CN">
  <context>
    <name>QPlatformTheme</name>
    <message>
      <source>OK</source>
      <translation>确定</translation>
    </message>
    <message>
      <source>&amp;OK</source>
      <translation>确定</translation>
    </message>
    <message>
      <source>&amp;Yes</source>
      <translation>确认</translation>
    </message>
    <message>
      <source>Yes</source>
      <translation>确认</translation>
    </message>
    <message>
      <source>&amp;No</source>
      <translation>取消</translation>
    </message>
    <message>
      <source>No</source>
      <translation>取消</translation>
    </message>
    <message>
      <source>&amp;Cancel</source>
      <translation>取消</translation>
    </message>
    <message>
      <source>Cancel</source>
      <translation>取消</translation>
    </message>
    <message>
      <source>&amp;Close</source>
      <translation>关闭</translation>
    </message>
    <message>
      <source>Close</source>
      <translation>关闭</translation>
    </message>
    <message>
      <source>&amp;Save</source>
      <translation>保存</translation>
    </message>
    <message>
      <source>Save</source>
      <translation>保存</translation>
    </message>
    <message>
      <source>&amp;Discard</source>
      <translation>放弃修改</translation>
    </message>
    <message>
      <source>Discard</source>
      <translation>放弃修改</translation>
    </message>
    <message>
      <source>&amp;Apply</source>
      <translation>应用</translation>
    </message>
    <message>
      <source>Apply</source>
      <translation>应用</translation>
    </message>
  </context>
</TS>
