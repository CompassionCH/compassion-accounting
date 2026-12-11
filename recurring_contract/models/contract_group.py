##############################################################################
#
#    Copyright (C) 2014-2017 Compassion CH (http://www.compassion.ch)
#    Releasing children from poverty in Jesus' name
#    @author: Cyril Sester <csester@compassion.ch>, Steve Ferry, Emanuel Cino
#
#    The licence is in the file __manifest__.py
#
##############################################################################
import logging
from datetime import date, datetime

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import config

logger = logging.getLogger(__name__)
test_mode = config.get("test_enable")

_logger = logging.getLogger(__name__)

ERROR_MESSAGE = "The {} of the linked contract should be the same for every contracts."


class ContractGroup(models.Model):
    _name = "recurring.contract.group"
    _description = "A group of contracts"
    _inherit = "mail.thread"
    _rec_name = "ref"
    _check_company_auto = True

    ##########################################################################
    #                                 FIELDS                                 #
    ##########################################################################
    advance_billing_months = fields.Integer(
        "Advance billing months",
        required=True,
        help="Advance billing allows you to generate invoices in "
        "advance. For example, you can generate the invoices "
        "for each month of the year and send them to the "
        "customer in january.",
        default=1,
    )
    company_id = fields.Many2one(
        "res.company",
        "Company",
        default=lambda self: self.env.company,
        index=True,
        required=True,
    )
    pricelist_id = fields.Many2one(
        "product.pricelist",
        "Pricelist",
        check_company=True,
        compute="_compute_pricelist",
        inverse="_inverse_pricelist",
        precompute=True,
        store=True,
        index=True,
        readonly=False,
    )
    currency_id = fields.Many2one(
        "res.currency",
        "Currency",
        compute="_compute_currency",
    )
    payment_mode_id = fields.Many2one(
        "account.payment.mode",
        "Payment mode",
        domain=[("payment_type", "=", "inbound")],
        tracking=True,
        readonly=False,
        check_company=True,
    )
    last_paid_invoice_date = fields.Date(
        compute="_compute_last_paid_invoice", string="Last paid invoice date"
    )
    nb_invoices = fields.Integer(compute="_compute_invoices")
    # Define the next time a partner should rereceive an invoice
    invoice_suspended_until = fields.Date(
        help="Date at which the sponsor should receive invoices again.",
        tracking=True,
    )
    partner_id = fields.Many2one(
        "res.partner",
        "Partner",
        required=True,
        ondelete="cascade",
        tracking=True,
        readonly=False,
        check_company=True,
    )
    ref = fields.Char("Reference", tracking=True)
    recurring_unit = fields.Selection(
        [("month", "Month(s)"), ("year", "Year(s)")],
        "Recurrence",
        default="month",
        required=True,
    )
    recurring_value = fields.Integer("Generate every", default=1, required=True)
    month_interval = fields.Integer(compute="_compute_month_interval")
    contract_ids = fields.One2many(
        "recurring.contract", "group_id", "Contracts", readonly=True
    )
    active_contract_ids = fields.One2many(
        "recurring.contract",
        "group_id",
        "Active contracts",
        compute="_compute_active_contracts",
    )
    has_active_contracts = fields.Boolean(
        compute="_compute_active_contracts",
        search="_search_has_active_contracts",
    )
    current_invoice_date = fields.Date(
        compute="_compute_current_invoice_date",
        help="Gives the current invoice date for the contract group, "
        "either the current month or the next one depending the settings.",
    )

    ##########################################################################
    #                             FIELDS METHODS                             #
    ##########################################################################
    @api.depends("contract_ids", "contract_ids.state")
    def _compute_active_contracts(self):
        for pay_opt in self:
            pay_opt.active_contract_ids = pay_opt.contract_ids.filtered(
                lambda c: c.state in ("active", "waiting")
            )
            pay_opt.has_active_contracts = pay_opt.active_contract_ids

    def _search_has_active_contracts(self, operator, value):
        if operator not in ("=", "!=") or value not in (True, False):
            return [("id", "in", [])]
        active_contracts = self.env["recurring.contract"].search(
            [("state", "in", ("active", "waiting"))]
        )
        if value is True and operator == "=":
            return [("id", "in", active_contracts.mapped("group_id").ids)]
        else:
            return [("id", "not in", active_contracts.mapped("group_id").ids)]

    def _compute_last_paid_invoice(self):
        for group in self:
            group.last_paid_invoice_date = max(
                [
                    c.last_paid_invoice_date
                    for c in group.active_contract_ids
                    if c.last_paid_invoice_date
                ]
                or [False]
            )

    @api.depends(
        "contract_ids.state",
        "contract_ids.invoice_line_ids",
        "contract_ids.invoice_line_ids.payment_state",
        "contract_ids.invoice_line_ids.parent_state",
    )
    def _compute_invoices(self):
        for pay_opt in self:
            pay_opt.nb_invoices = len(pay_opt._get_open_invoices())

    def _get_open_invoices(self):
        """Invoices displayed by the "Open invoices" stat button.

        Same contract as recurring.contract._get_open_invoices(): the counter
        and the list opened by the button both go through this method.
        """
        return self.mapped(
            "active_contract_ids.invoice_line_ids.move_id"
        )._filter_open_invoices()

    @staticmethod
    def day_selection():
        return [(str(day), str(day)) for day in range(1, 32)]

    def _compute_month_interval(self):
        for group in self:
            group.month_interval = group.recurring_value * (
                1 if group.recurring_unit == "month" else 12
            )

    def _compute_current_invoice_date(self):
        for group in self:
            start_date, offset = group._calculate_start_date_and_offset()
            group.current_invoice_date = start_date + relativedelta(months=offset)

    @api.depends("partner_id", "company_id")
    def _compute_pricelist(self):
        for group in self:
            group.pricelist_id = group.partner_id.with_company(
                group.company_id
            ).property_product_pricelist

    def _inverse_pricelist(self):
        # Update contract prices when changing the pricelist on the contract group
        contracts = self.contract_ids.filtered(
            lambda c: c.state not in ("cancelled", "terminated")
        )
        contracts.contract_line_ids.on_change_product_id()

    def _compute_currency(self):
        for group in self:
            group.currency_id = (
                group.pricelist_id.currency_id
                or group.company_id.currency_id
                or group.partner_id.country_id.currency_id
            )

    ##########################################################################
    #                              ORM METHODS                               #
    ##########################################################################
    def write(self, vals):
        """
        Perform various check at contract modifications
        - Advance billing increased or decrease
        - Recurring value or unit changes
        """
        if vals.get("invoice_suspended_until"):
            if (
                fields.Date.from_string(vals["invoice_suspended_until"])
                < datetime.today().date()
            ):
                raise UserError(
                    _(
                        "The suspension of invoices has to be in the future ! "
                        "(Invoice Suspended Until field)"
                    )
                )
        res = super().write(vals)
        self._updt_invoices_cg(vals)
        return res

    ##########################################################################
    #                              VIEWS ACTIONS                             #
    ##########################################################################
    def open_invoices(self):
        self.ensure_one()
        return {
            "name": _("Open invoices"),
            "type": "ir.actions.act_window",
            "view_mode": "list,form",
            "res_model": "account.move",
            "domain": [("id", "in", self._get_open_invoices().ids)],
            "target": "current",
        }

    def button_generate_invoices(self):
        """Immediately generate invoices for the contract group."""
        before_invoice_ids = set(
            self.mapped("active_contract_ids.invoice_line_ids.move_id").ids
        )
        self.with_context(queue_job__no_delay=True).with_company(
            self.company_id
        ).generate_invoices()
        after_invoice_ids = set(
            self.mapped("active_contract_ids.invoice_line_ids.move_id").ids
        )
        notification = {
            "type": "ir.actions.client",
        }
        if after_invoice_ids - before_invoice_ids:
            notification["tag"] = "reload"
        else:
            msg = _(
                "The generation didn't created any new invoices. This could "
                "be because the sponsorship already have the correct invoices open."
            )
            notification.update(
                {
                    "tag": "display_notification",
                    "params": {
                        "title": _("Generation of Invoices"),
                        "message": msg,
                        "type": "info",
                    },
                }
            )
        return notification

    ##########################################################################
    #                             PRIVATE METHODS                            #
    ##########################################################################
    @api.model
    def generate_from_cron(self):
        """Entry point for the daily invoice generation cron."""
        groups = self.search(
            [
                "|",
                ("invoice_suspended_until", "=", False),
                ("invoice_suspended_until", "<", fields.Date.today()),
                ("has_active_contracts", "=", True),
            ]
        )
        groups.generate_invoices()

    def generate_invoices(self):
        for group in self:
            group.with_delay_sh(
                "_generate_invoices",
                channel="root.accounting",
                priority=100,
                identity_key=self._name + ".generate_invoices." + str(group.id),
            )

    def _generate_invoices(self):
        """Checks all contracts and generate invoices if needed.
        Create an invoice per contract group per date.
        """
        _logger.info(
            f"Starting generation of invoices for contract groups : {self.ids}"
        )

        # Set to track processed invoices to avoid duplication
        processed_invoices = set()

        for group in self:
            # Calculate the initial invoicing date and starting offset
            invoicing_date, starting_offset = group._calculate_start_date_and_offset()

            # Iterate through invoice offsets to generate invoices.
            # Upper bound (exclusive) = advance_billing_months + 1, independent
            # of starting_offset: starting_offset only shifts where the range
            # starts (0 = current month, 1 = skip to next month for a waiting
            # contract), it must not also shift where it ends, or the number
            # of invoices generated changes depending on offset.
            #
            #   rec val | rec unit| advance | mo | offset| invoices
            #   1       | month   |  1      |  1 |   0   | 2 (curr + next month)
            #   1       | month   |  1      |  1 |   1   | 1 (next month)
            #   1       | month   | 12      |  1 |   0   | 13 (curr + 12 more)
            #   1       | year    | 12      | 12 |   0   | 2 (curr+next yr)
            #
            # _should_skip_invoice_generation will skip any period already covered
            # by an existing non-cancelled invoice, so re-running is always safe.
            for invoice_offset in range(
                starting_offset,
                group.advance_billing_months + 1,
                group.month_interval,
            ):
                # Calculate the current invoicing date for this offset
                current_invoicing_date = invoicing_date + relativedelta(
                    months=invoice_offset
                )

                # Check if invoice generation should be skipped for this date
                if group._should_skip_invoice_generation(
                    current_invoicing_date, group.active_contract_ids
                ):
                    continue

                # Create a unique key for the invoice to track it
                invoice_key = (group.id, current_invoicing_date)

                # Check if the invoice for this key has already been processed
                if invoice_key not in processed_invoices:
                    # Process invoice generation if not already processed
                    group.with_company(group.company_id)._process_invoice_generation(
                        current_invoicing_date
                    )
                    # Add the invoice key to the set of processed invoices
                    processed_invoices.add(invoice_key)

        # Refresh state to check whether invoices are missing in some contracts
        self.mapped("active_contract_ids")._compute_missing_invoices()
        _logger.info("Process successfully generated invoices")

    def _calculate_start_date_and_offset(self):
        """
        Calculate the start date and the offset
        to know if we should generate the current month or not.
        Start date will be the first of the current month and the offset will be 1
        if the next invoice should be for the next month.
        @return: date, int
        """
        self.ensure_one()
        settings_obj = (
            self.env["res.config.settings"].sudo().with_company(self.company_id)
        )
        curr_month = settings_obj.get_param_multi_company(
            "recurring_contract.do_generate_curr_month"
        )
        block_day = settings_obj.get_param_multi_company(
            "recurring_contract.invoice_block_day"
        )
        start_date = date.today()
        if self.invoice_suspended_until and self.invoice_suspended_until > start_date:
            start_date = self.invoice_suspended_until
        start_date = start_date.replace(day=1)
        offset = 0
        # Only apply offset if there are waiting contracts
        has_waiting_contracts = any(
            contract.state == "waiting" for contract in self.active_contract_ids
        )
        if has_waiting_contracts and (
            curr_month != "True" or start_date.day > int(block_day)
        ):
            offset = 1
        return start_date, offset

    def _should_skip_invoice_generation(
        self, invoicing_date, contracts, skip_suspended=True
    ):
        """Determine if invoice generation should be skipped."""
        self.ensure_one()
        is_suspended = (
            self.invoice_suspended_until
            and self.invoice_suspended_until > invoicing_date
        )
        if skip_suspended and is_suspended:
            return True
        open_invoices = self.env["account.move"].search(
            [
                ("invoice_date", "=", invoicing_date),
                ("partner_id", "=", self.partner_id.id),
                ("move_type", "=", "out_invoice"),
                ("state", "not in", ["cancel"]),
                ("line_ids.contract_id", "in", contracts.ids),
                ("line_ids.product_id", "in", contracts.mapped("product_ids").ids),
            ]
        )
        has_all_invoices = len(contracts) == len(
            open_invoices.mapped("line_ids.contract_id")
        )
        return has_all_invoices

    def _process_invoice_generation(self, invoicing_date):
        self.ensure_one()
        active_contracts = self.active_contract_ids
        open_invoices = active_contracts.mapped("open_invoice_ids").filtered(
            lambda i: (i.invoice_date or i.date) >= invoicing_date
            and (i.invoice_date or i.date).year == invoicing_date.year
        )

        # invoice already open we complete the move lines
        current_rec_unit_date = getattr(invoicing_date, self.recurring_unit)
        # Keep invoice from the same month or year
        # (depending on the recurring unit)
        open_invoice = open_invoices.filtered(
            lambda m: getattr(m.invoice_date or m.date, self.recurring_unit)
            == current_rec_unit_date
        )
        if len(open_invoice) > 1:
            raise ValueError(f"Found more than one open invoice on {invoicing_date}.")

        if open_invoice:
            # Retrieve account_move_line already existing for this contract
            acc_move_line_curr_contr = open_invoice.mapped("invoice_line_ids").filtered(
                lambda line: line.contract_id in active_contracts
                and line.product_id
                in active_contracts.mapped("contract_line_ids.product_id")
            )
            move_line_contract_ids = acc_move_line_curr_contr.mapped("contract_id")
            move_line_product_ids = acc_move_line_curr_contr.mapped("product_id")
            already_paid_cl = (
                self.env["account.move.line"]
                .search(
                    [
                        ("invoice_date", "=", invoicing_date),
                        ("contract_id", "in", self.active_contract_ids.ids),
                        (
                            "product_id",
                            "in",
                            self.active_contract_ids.mapped("product_ids").ids,
                        ),
                        ("payment_state", "in", ("paid", "in_payment")),
                    ]
                )
                .mapped("contract_id.contract_line_ids")
            )
            contract_lines_to_inv = active_contracts.mapped(
                "contract_line_ids"
            ).filtered(
                lambda contract_line: (
                    contract_line.contract_id not in move_line_contract_ids
                    or contract_line.product_id not in move_line_product_ids
                )
                and contract_line not in already_paid_cl
            )
            open_invoice.button_draft()
            open_invoice.write(
                {
                    "invoice_line_ids": [
                        (
                            0,
                            0,
                            self.build_inv_line_data(
                                invoicing_date=invoicing_date, contract_line=cl
                            ),
                        )
                        for cl in contract_lines_to_inv
                    ],
                    "payment_mode_id": self.payment_mode_id.id,
                }
            )
            open_invoice.action_post()
        else:
            # Building invoices data
            inv_data = self._build_invoice_gen_data(invoicing_date)
            # Creating the actual invoice
            _logger.info(f"Generating invoice : {inv_data}")
            invoice = self.env["account.move"].create(inv_data)
            # If the invoice has something to be paid we post it to activate it
            if invoice.invoice_line_ids:
                invoice.action_post()
            else:
                _logger.warning(
                    f"Invoice tried to generate a 0 amount invoice for"
                    f"payment option {self.id}"
                )
                invoice.unlink()

    def _build_invoice_gen_data(self, invoicing_date, gift_wizard=False):
        """Setup a dict with data passed to invoice.create.
        If any custom data is wanted in invoice from contract group, just
        inherit this method.
        """
        self.ensure_one()
        contracts = self.active_contract_ids
        # Filter the contract line already paid
        already_paid_cl = (
            self.env["account.move.line"]
            .search(
                [
                    ("invoice_date", "=", invoicing_date),
                    ("contract_id", "in", contracts.ids),
                    (
                        "product_id",
                        "in",
                        contracts.mapped("product_ids").ids,
                    ),
                    ("payment_state", "in", ("paid", "in_payment")),
                ]
            )
            .mapped("contract_id.contract_line_ids")
        )
        # we use the first contract because the information we retrieve
        # has to be shared between all the contracts of the list
        reference_contract = contracts[0]
        partner_id = self._get_partner_for_contract(reference_contract, gift_wizard).id
        journal = self.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", self.company_id.id)], limit=1
        )
        if not journal:
            raise UserError(
                _("No sale journal found for company %s") % self.company_id.name
            )
        inv_data = {
            "payment_reference": self.ref,  # Accountant reference
            "ref": self.ref,  # Internal reference
            "move_type": "out_invoice",
            "partner_id": partner_id,
            "journal_id": journal.id,
            "currency_id": self.currency_id.id,
            "invoice_date": invoicing_date,  # Accountant date
            "pricelist_id": self.pricelist_id.id,
            "payment_mode_id": self.payment_mode_id.id,
            "company_id": self.company_id.id,
            "partner_bank_id": self.payment_mode_id.fixed_journal_id.bank_account_id.id
            if self.payment_mode_id.bank_account_link == "fixed"
            else False,
            # Field for the invoice_due_date to be automatically calculated
            "invoice_payment_term_id": self.partner_id.property_payment_term_id.id
            or self.env.ref("account.account_payment_term_immediate").id,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    self.build_inv_line_data(
                        invoicing_date=invoicing_date,
                        gift_wizard=gift_wizard,
                    ),
                )
            ]
            if gift_wizard
            else [
                (
                    0,
                    0,
                    self.build_inv_line_data(
                        invoicing_date=invoicing_date, contract_line=cl
                    ),
                )
                for cl in (contracts.mapped("contract_line_ids") - already_paid_cl)
                if cl
            ],
            "narration": "\n".join(
                [
                    "" if not comment else comment
                    for comment in self.mapped("active_contract_ids.comment")
                ]
                or ""
            ),
        }
        return inv_data

    def build_inv_line_data(
        self, invoicing_date=False, gift_wizard=False, contract_line=False
    ):
        """
        Set up a dictionary with data passed to
        `self.env['account.move.line'].create({})`.
        :return: a dictionary
        """
        self.ensure_one()
        if contract_line:
            qty = contract_line.quantity
            contract = contract_line.contract_id
            product = contract_line.product_id.with_company(self.company_id.id)
            line_name = product.name
            if contract_line.amount_from_pricelist:
                price = self.pricelist_id._get_product_price(
                    product, qty, date=invoicing_date
                )
            else:
                price = contract_line.amount
        elif gift_wizard:
            qty = gift_wizard.quantity
            contract = gift_wizard.contract_id
            product = gift_wizard.product_id.with_company(self.company_id.id)
            price = gift_wizard.amount
            line_name = gift_wizard.description or product.name
        else:
            raise ValueError(
                "This method should get a contract_line or a product and quantity"
            )

        return {
            "name": line_name,
            "price_unit": price,
            "quantity": qty,
            "product_id": product.id,
            "contract_id": contract.id,
            "account_id": (
                product.property_account_income_id
                or product.categ_id.property_account_income_categ_id
            ).id,
        }

    def _updt_invoices_cg(self, vals):
        """method to update invoices on contrat group (cg)
        :params vals dict of value that has been modified on the cg
        """
        if any(key in vals for key in ("payment_mode_id", "ref")):
            invoices = self.mapped("active_contract_ids.open_invoice_ids")
            data_invs = invoices._build_invoices_data(
                ref=vals.get("ref"), pay_mode_id=vals.get("payment_mode_id")
            )
            if data_invs:
                invoices.update_open_invoices(data_invs)
        if "advance_billing_months" in vals:
            # In case the advance_billing_months is greater than before
            # we should generate more invoices
            self.active_contract_ids.button_generate_invoices()

    def _get_partner_for_contract(self, contract, gift_wizard=False):
        return contract.partner_id
