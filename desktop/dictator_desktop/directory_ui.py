"""Company and contact directory."""

from uuid import uuid4

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from .team_ui import action, card, save_dialog, text_label
from .ui import catalog_selection, catalog_table, fill_catalog_table


class DirectoryControls:
    def build_directory(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(38, 34, 38, 24)
        layout.setSpacing(16)
        title = QHBoxLayout()
        title.addWidget(text_label("Справочник", "pageTitle"), 1)
        self.directory_login = action("Подключить команду", lambda: self.navigate(self.team_page))
        self.directory_add_company = action("Новая компания", lambda: self.create_directory_entry(contact=False))
        self.directory_add_contact = action("Новый контакт", lambda: self.create_directory_entry(contact=True), "primary")
        for button in (self.directory_login, self.directory_add_company, self.directory_add_contact):
            title.addWidget(button)
        layout.addLayout(title)
        self.directory_search = QLineEdit()
        self.directory_search.setPlaceholderText("Поиск по компании или имени")
        self.directory_search.setAccessibleName("Поиск в справочнике")
        layout.addWidget(self.directory_search)

        lists = QHBoxLayout()
        lists.setSpacing(16)
        self.directory_companies = catalog_table("Компании", ("Компания",))
        self.directory_people = catalog_table("Контакты", ("Имя", "Отдел или должность"))
        for table, width in ((self.directory_companies, 2), (self.directory_people, 3)):
            surface, box = card(page)
            box.addWidget(table)
            lists.addWidget(surface, width)
        layout.addLayout(lists, 1)
        self.directory_status = text_label(muted=True)
        layout.addWidget(self.directory_status)
        self.directory_selection = None
        self.directory_search.textChanged.connect(self.render_directory)
        self.directory_companies.currentItemChanged.connect(self.render_directory_contacts)
        return page

    def refresh_visible_directory(self):
        if self.pages.currentWidget() is self.directory_page:
            self.render_directory()

    def render_directory(self, *_):
        directory = self.team.directory
        query = self.directory_search.text().strip().casefold()
        matches = {contact["company_id"] for contact in directory["contacts"] if query in contact["name"].casefold()}
        companies = sorted(directory["companies"], key=lambda item: item["name"].casefold())
        rows = [(item["id"], (item["name"],)) for item in companies
                if query in item["name"].casefold() or item["id"] in matches]
        selected = self.directory_selection
        fill_catalog_table(self.directory_companies, rows, selected)
        if selected and catalog_selection(self.directory_companies) == selected:
            self.directory_selection = None
        online = bool(self.team.token)
        self.directory_login.setVisible(not online)
        self.directory_add_company.setEnabled(online)
        self.directory_add_contact.setEnabled(online)
        self.render_directory_contacts()

    def render_directory_contacts(self, *_):
        company = catalog_selection(self.directory_companies)
        directory = self.team.directory
        query = self.directory_search.text().strip().casefold()
        company_name = next((item["name"] for item in directory["companies"] if item["id"] == company), "")
        contacts = sorted(directory["contacts"], key=lambda item: item["name"].casefold())
        rows = [(item["id"], (item["name"], item["role"] or "—")) for item in contacts
                if item["company_id"] == company and query in f'{company_name} {item["name"]}'.casefold()]
        fill_catalog_table(self.directory_people, rows)
        if not self.team.token:
            message = "Войдите в команду, чтобы добавлять компании и контакты."
        elif not company:
            message = "По этому запросу ничего не найдено." if query else "Добавьте компанию или сразу создайте первый контакт."
        elif not rows:
            message = "У выбранной компании пока нет контактов." if not query else "Подходящих контактов нет."
        else:
            message = ""
        self.directory_status.setText(message)
        self.directory_status.setVisible(bool(message))

    def create_directory_entry(self, *, contact):
        if not self.team.token:
            return
        dialog, form, save, status = save_dialog(
            self, "Новый контакт" if contact else "Новая компания", "Создать",
        )
        company_name = QLineEdit()
        company_name.setMaxLength(160)
        companies = QComboBox()
        companies.setAccessibleName("Компания")
        name, role = QLineEdit(), QLineEdit()
        if contact:
            name.setMaxLength(80)
            role.setMaxLength(100)
            role.setPlaceholderText("Необязательно")
            form.addRow("&Имя", name)
            for item in sorted(self.team.directory["companies"], key=lambda item: item["name"].casefold()):
                companies.addItem(item["name"], item["id"])
            companies.addItem("Новая компания", None)
            selected = companies.findData(catalog_selection(self.directory_companies))
            if selected >= 0:
                companies.setCurrentIndex(selected)
            form.addRow("&Компания", companies)
            form.addRow("Название новой компании", company_name)
            companies.currentIndexChanged.connect(lambda: form.setRowVisible(company_name, companies.currentData() is None))
            form.setRowVisible(company_name, companies.currentData() is None)
            form.addRow("&Роль", role)
            name.setFocus()
        else:
            form.addRow("&Название", company_name)
            company_name.setFocus()
        identifier = uuid4()
        seen = None

        def submit():
            nonlocal identifier, seen
            if not self.team.token:
                status.setText("Войдите в команду и повторите.")
                return
            company_id = companies.currentData() if contact else None
            company = company_name.text().strip()
            if (contact and not name.text().strip()) or (not company_id and not company):
                status.setText("Укажите имя и компанию." if contact else "Укажите название компании.")
                return
            values = {"company_id": company_id} if company_id else {"company_name": company}
            if contact:
                values.update(name=name.text().strip(), role=role.text().strip())
            if seen is not None and values != seen:
                identifier = uuid4()
            seen = values
            save.setEnabled(False)
            status.setText("Сохраняем…")

            def accepted(value, *_):
                self.directory_selection = value["company"]["id"] if contact else value["id"]
                self.directory_search.clear()
                dialog.accept()
                self.team.refresh_directory()
                self.voice_sync.sync()

            def failed(message, code, payload):
                save.setEnabled(True)
                status.setText(message)
                if code == 401:
                    self.team.problem(message, code, payload)

            resource = "contacts" if contact else "companies"
            self.team.request("PUT", f"directory/{resource}/{identifier}", accepted, token=self.team.token,
                              data=values, failed=failed)

        save.clicked.connect(submit)
        dialog.exec()
