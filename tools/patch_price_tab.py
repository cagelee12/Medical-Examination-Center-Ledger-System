# -*- coding: utf-8 -*-
"""把价格页拆成两页：价格与项目设置（台账类型 + 价目表）、套餐模板。"""
import pathlib

p = pathlib.Path("ledger/main_window.py")
s = p.read_text(encoding="utf-8")

i1 = s.index("    def _build_price_tab(self):")
i2 = s.index("    def _build_data_tab(self):")

NEW = '''    def _build_price_tab(self):
        """价格与项目设置：左「台账类型」+ 右「体检项目与默认价格」。

        套餐模板已拆成独立栏目（见 _build_package_tab）：模板用得比价目表频繁，
        两张大表挤在一张卡片里，谁都看不全。
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        channel_card = make_card()
        channel_layout = QVBoxLayout(channel_card)
        channel_layout.setContentsMargins(18, 16, 18, 16)
        columns = QHBoxLayout()
        columns.setSpacing(16)

        # ---- 左：台账类型 ----
        left_column = QVBoxLayout()
        left_column.setSpacing(8)
        channel_title_row = QHBoxLayout()
        channel_title = QLabel("台账类型")
        channel_title.setObjectName("sectionTitle")
        channel_title_row.addWidget(channel_title)
        channel_title_row.addStretch()
        self.channel_search = QLineEdit()
        self.channel_search.setPlaceholderText("搜索类型名称…")
        self.channel_search.setClearButtonEnabled(True)
        self.channel_search.setFixedWidth(120)
        self.channel_search.textChanged.connect(lambda text: self._filter_name_table(self.channel_table, text))
        channel_title_row.addWidget(self.channel_search)
        add_channel_button = primary_button("新增台账类型")
        add_channel_button.clicked.connect(self.add_channel_dialog)
        channel_title_row.addWidget(add_channel_button)
        channel_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.channel_table, "台账类型")))
        left_column.addLayout(channel_title_row)
        # 说明文字必须自动换行：不换行时 QLabel 的最小宽度 = 整行文字宽度（实测 728px），
        # 左右分栏后两栏的说明并排就把整页撑到 1555px，超出视口又滚不动。
        channel_hint = QLabel(
            "模板原有 5 类始终保留导出工作表；新增类型导出时追加工作表。停用后不再用于新增台账，历史记录保持不变。"
        )
        channel_hint.setWordWrap(True)
        left_column.addWidget(channel_hint)
        self.channel_table = QTableWidget(0, 3)
        self.channel_table.setHorizontalHeaderLabels(("类型", "状态", "操作"))
        self.channel_table.verticalHeader().setVisible(False)
        self.channel_table.verticalHeader().setDefaultSectionSize(30)
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.channel_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.channel_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # "类型"列吃剩余宽度即可，不再限制表宽
        self.channel_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.channel_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setStretchLastSection(False)
        self.channel_table.setMinimumHeight(120)
        self.channel_table.setMaximumHeight(220)
        left_column.addWidget(self.channel_table, 1)
        columns.addLayout(left_column, 1)

        divider = QFrame()
        divider.setFrameShape(QFrame.VLine)
        divider.setFixedWidth(1)
        divider.setStyleSheet("background: #EDF1F6; border: none;")
        columns.addWidget(divider)

        # ---- 右：体检项目与默认价格 ----
        right_column = QVBoxLayout()
        right_column.setSpacing(8)
        price_title_row = QHBoxLayout()
        price_title = QLabel("体检项目与默认价格")
        price_title.setObjectName("sectionTitle")
        price_title_row.addWidget(price_title)
        price_title_row.addStretch()
        self.item_search = QLineEdit()
        self.item_search.setPlaceholderText("搜索项目名称…")
        self.item_search.setClearButtonEnabled(True)
        self.item_search.setFixedWidth(140)
        self.item_search.textChanged.connect(lambda text: self._filter_name_table(self.price_table, text))
        price_title_row.addWidget(self.item_search)
        add_item_button = primary_button("新增项目")
        add_item_button.clicked.connect(self.add_item_dialog)
        price_title_row.addWidget(add_item_button)
        price_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.price_table, "体检项目与默认价格")))
        right_column.addLayout(price_title_row)
        price_hint = QLabel(
            "折后价 = 每份返款 × 数量，也就是返给做检查科室的钱。"
            "三项都能改，改完点「保存价格设置」生效；折后价 = 每份返款 × 数量，除不尽时以每份返款为准。"
            "这里改的是默认价，已记录的账不受影响。"
        )
        price_hint.setWordWrap(True)
        right_column.addWidget(price_hint)
        self.price_table = QTableWidget(0, 7)
        # 表头去掉"（元）/(份·次)"这类后缀：半栏宽度下会各自撑到 110px 以上，
        # 七列加起来直接顶出卡片。单位写在说明里，表头只留字段名。
        self.price_table.setHorizontalHeaderLabels(
            ("项目", "单价", "数量", "每份返款", "折后价", "状态", "操作")
        )
        self.price_table.verticalHeader().setVisible(False)
        self.price_table.verticalHeader().setDefaultSectionSize(36)
        self.price_table.setAlternatingRowColors(True)
        self.price_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.price_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.price_table.horizontalHeader()
        header.setMinimumSectionSize(64)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        for col in range(1, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        header.setStretchLastSection(False)
        self.price_table.setColumnWidth(0, 150)
        self.price_table.setColumnWidth(6, 176)
        # 最小高 300：125% 缩放或 1366×768 这类小屏下，表格会被布局压到最小高，
        # 240 时视口只放得下 5 行多、最后一行被截成半行。
        self.price_table.setMinimumHeight(300)
        right_column.addWidget(self.price_table, 1)
        price_buttons = QHBoxLayout()
        price_buttons.addStretch()
        reset_button = QPushButton("恢复模板默认值")
        reset_button.clicked.connect(self.reset_prices)
        save_button = primary_button("保存价格设置")
        save_button.clicked.connect(self.save_prices)
        price_buttons.addWidget(reset_button)
        price_buttons.addWidget(save_button)
        right_column.addLayout(price_buttons)
        columns.addLayout(right_column, 2)

        channel_layout.addLayout(columns)
        layout.addWidget(channel_card, 1)
        return make_scroll_page(tab)

    def _build_package_tab(self):
        """套餐模板独立栏目：一屏看清每个套餐包含哪些项目。

        登记页的套餐下拉、套用按钮都读这里的同一份数据（db.get_packages）。
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        card = make_card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)
        title_row = QHBoxLayout()
        title = QLabel("套餐模板")
        title.setObjectName("sectionTitle")
        title_row.addWidget(title)
        title_row.addStretch()
        # 搜索框按"套餐名 + 包含项目"匹配：既能按名字找，也能查"哪些套餐含彩超"
        self.package_search = QLineEdit()
        self.package_search.setPlaceholderText("搜索套餐或项目…")
        self.package_search.setClearButtonEnabled(True)
        self.package_search.setFixedWidth(220)
        self.package_search.textChanged.connect(self._filter_package_table)
        title_row.addWidget(self.package_search)
        add_package_button = primary_button("新增套餐")
        add_package_button.clicked.connect(self.add_package_dialog)
        title_row.addWidget(add_package_button)
        title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.package_table, "套餐模板")))
        card_layout.addLayout(title_row)
        package_hint = QLabel(
            "把常用项目组合存成套餐，登记时选套餐点「套用」就能一次带入全部项目。"
            "套餐里的单价与每份返款是套餐自己的价，改这里或改默认价都互不影响；"
            "留空才跟随默认价。改套餐、停用、删除都不会影响已记录的账目。"
        )
        package_hint.setWordWrap(True)
        card_layout.addWidget(package_hint)
        self.package_table = QTableWidget(0, 4)
        self.package_table.setHorizontalHeaderLabels(("套餐名称", "包含项目", "状态", "操作"))
        self.package_table.verticalHeader().setVisible(False)
        self.package_table.verticalHeader().setDefaultSectionSize(34)
        self.package_table.setAlternatingRowColors(True)
        self.package_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.package_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.package_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        package_header = self.package_table.horizontalHeader()
        package_header.setSectionResizeMode(0, QHeaderView.Fixed)
        package_header.setSectionResizeMode(1, QHeaderView.Stretch)
        package_header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        package_header.setSectionResizeMode(3, QHeaderView.Fixed)
        package_header.setStretchLastSection(False)
        self.package_table.setColumnWidth(0, 220)
        self.package_table.setColumnWidth(3, 190)
        self.package_table.setMinimumHeight(320)
        card_layout.addWidget(self.package_table, 1)
        # 搜索一个都不匹配时，光看空表格会以为套餐被删光了，给一句提示
        self.package_empty_hint = QLabel("没有匹配的套餐，换个关键词，或点搜索框右侧的 × 清空。")
        self.package_empty_hint.setObjectName("subtitle")
        self.package_empty_hint.setWordWrap(True)
        self.package_empty_hint.setVisible(False)
        card_layout.addWidget(self.package_empty_hint)
        layout.addWidget(card, 1)
        return make_scroll_page(tab)

'''

s = s[:i1] + NEW + s[i2:]
p.write_text(s, encoding="utf-8")
print("替换完成，文件行数:", len(s.splitlines()))
