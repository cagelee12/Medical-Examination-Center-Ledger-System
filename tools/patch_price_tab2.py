# -*- coding: utf-8 -*-
"""价格页改为上下排布：上价目表（全宽），下台账类型（全宽）。"""
import pathlib

p = pathlib.Path("ledger/main_window.py")
s = p.read_text(encoding="utf-8")

i1 = s.index("    def _build_price_tab(self):")
i2 = s.index("    def _build_package_tab(self):")

NEW = '''    def _build_price_tab(self):
        """价格与项目设置：上「体检项目与默认价格」，下「台账类型」。

        套餐模板已拆成独立栏目（见 _build_package_tab）。这里两个板块上下排：
        并排试过，七列价目表在右半栏里连"状态/操作"都露不出来，左栏的标题和
        按钮也被挤成半个字——同页不等于必须并排。
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        # ---- 上：体检项目与默认价格 ----
        price_card = make_card()
        price_layout = QVBoxLayout(price_card)
        price_layout.setContentsMargins(18, 16, 18, 16)
        price_layout.setSpacing(8)
        price_title_row = QHBoxLayout()
        price_title = QLabel("体检项目与默认价格")
        price_title.setObjectName("sectionTitle")
        price_title_row.addWidget(price_title)
        price_title_row.addStretch()
        self.item_search = QLineEdit()
        self.item_search.setPlaceholderText("搜索项目名称…")
        self.item_search.setClearButtonEnabled(True)
        self.item_search.setFixedWidth(180)
        self.item_search.textChanged.connect(lambda text: self._filter_name_table(self.price_table, text))
        price_title_row.addWidget(self.item_search)
        add_item_button = primary_button("新增项目")
        add_item_button.clicked.connect(self.add_item_dialog)
        price_title_row.addWidget(add_item_button)
        price_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.price_table, "体检项目与默认价格")))
        price_layout.addLayout(price_title_row)
        price_hint = QLabel(
            "折后价 = 每份返款 × 数量（部位/次数），也就是要返给做检查科室的钱。"
            "三项都能改：改数量或每份返款会自动算折后价，也可以直接填折后价。"
            "这里改的是默认价，已记录的账和历史价都不受影响。"
        )
        price_hint.setWordWrap(True)
        price_layout.addWidget(price_hint)
        self.price_table = QTableWidget(0, 7)
        self.price_table.setHorizontalHeaderLabels(
            ("项目", "默认单价（元）", "数量（份/次）", "每份返款（元）", "默认折后价（元）", "状态", "操作")
        )
        self.price_table.verticalHeader().setVisible(False)
        self.price_table.verticalHeader().setDefaultSectionSize(36)
        self.price_table.setAlternatingRowColors(True)
        self.price_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.price_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.price_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        for col in range(1, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        header.setStretchLastSection(False)
        self.price_table.setColumnWidth(0, 200)
        self.price_table.setColumnWidth(6, 208)
        # 最小高 300：小屏下布局会把表格压到最小高，240 时最后一行只露半截
        self.price_table.setMinimumHeight(300)
        price_layout.addWidget(self.price_table, 1)
        price_buttons = QHBoxLayout()
        price_buttons.addStretch()
        reset_button = QPushButton("恢复模板默认值")
        reset_button.clicked.connect(self.reset_prices)
        save_button = primary_button("保存价格设置")
        save_button.clicked.connect(self.save_prices)
        price_buttons.addWidget(reset_button)
        price_buttons.addWidget(save_button)
        price_layout.addLayout(price_buttons)
        layout.addWidget(price_card, 1)

        # ---- 下：台账类型 ----
        channel_card = make_card()
        channel_layout = QVBoxLayout(channel_card)
        channel_layout.setContentsMargins(18, 14, 18, 14)
        channel_layout.setSpacing(8)
        channel_title_row = QHBoxLayout()
        channel_title = QLabel("台账类型")
        channel_title.setObjectName("sectionTitle")
        channel_title_row.addWidget(channel_title)
        channel_title_row.addStretch()
        self.channel_search = QLineEdit()
        self.channel_search.setPlaceholderText("搜索类型名称…")
        self.channel_search.setClearButtonEnabled(True)
        self.channel_search.setFixedWidth(180)
        self.channel_search.textChanged.connect(lambda text: self._filter_name_table(self.channel_table, text))
        channel_title_row.addWidget(self.channel_search)
        add_channel_button = primary_button("新增台账类型")
        add_channel_button.clicked.connect(self.add_channel_dialog)
        channel_title_row.addWidget(add_channel_button)
        channel_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.channel_table, "台账类型")))
        channel_layout.addLayout(channel_title_row)
        # 说明文字必须自动换行：不换行时 QLabel 的最小宽度 = 整行文字宽度（实测 728px），
        # 会把整页撑宽到出不了横向滚动条。
        channel_hint = QLabel(
            "模板原有 5 类始终保留导出工作表；新增类型导出时追加工作表。停用后不再用于新增台账，历史记录保持不变。"
        )
        channel_hint.setWordWrap(True)
        channel_layout.addWidget(channel_hint)
        self.channel_table = QTableWidget(0, 3)
        self.channel_table.setHorizontalHeaderLabels(("类型", "状态", "操作"))
        self.channel_table.verticalHeader().setVisible(False)
        self.channel_table.verticalHeader().setDefaultSectionSize(30)
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.channel_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.channel_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.channel_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.channel_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setStretchLastSection(False)
        self.channel_table.setMinimumHeight(196)
        self.channel_table.setMaximumHeight(196)
        channel_layout.addWidget(self.channel_table)
        layout.addWidget(channel_card, 0)
        return make_scroll_page(tab)

'''

s = s[:i1] + NEW + s[i2:]
p.write_text(s, encoding="utf-8")
print("已重写 _build_price_tab")
