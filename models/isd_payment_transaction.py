# -*- coding: utf-8 -*-

from odoo import models, fields, api, SUPERUSER_ID, _
from odoo.exceptions import ValidationError, UserError
from datetime import timedelta, datetime, time
import pytz
import string
import random
import hashlib
import hmac
import json
import logging
import requests
import re
import base64
import uuid

_logger = logging.getLogger(__name__)


class IsdPaymentTransaction(models.Model):
    _name = 'isd_payment.transaction'
    _description = 'Payment Transaction'
    _order = 'create_date desc'
    _rec_name = 'transaction_id'

    # Relation
    payment_method_id = fields.Many2one(
        'isd_payment.method',
        string='Payment Method',
        required=True,
        ondelete='cascade',
        index=True
    )

    payment_provider = fields.Selection(
        related='payment_method_id.payment_provider',
        string='Provider',
        store=True,
        index=True,
    )

    active = fields.Boolean(string='Active', default=True)
    user_id = fields.Many2one(
        'res.users', string='Assigned User',
        default=lambda self: self.env.user,
        index=True,
        help='User responsible for this transaction'
    )

    # Transaction Info
    transaction_id = fields.Char(
        string='Transaction ID',
        required=True,
        index=True,
        copy=False,
        readonly=True,
        help='Unique transaction identifier'
    )
    amount = fields.Float(
        string='Amount',
        required=True,
        digits=(16, 2),
        help='Amount really charged, in the currency of the payment method'
    )
    currency = fields.Selection(
        related='payment_method_id.currency',
        string='Charge Currency', store=True, readonly=True,
        help='Currency the amount above is in'
    )
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        compute='_compute_currency_id', store=True, readonly=True,
        help='Same currency as a record, so monetary fields render correctly'
    )

    @api.depends('currency')
    def _compute_currency_id(self):
        usd = self.env.ref('base.USD', raise_if_not_found=False)
        vnd = self.env.ref('base.VND', raise_if_not_found=False)
        for record in self:
            record.currency_id = usd if record.currency == 'usd' else vnd
    description = fields.Char(
        string='Description',
        help='Optional description for this transaction'
    )
    branch = fields.Char(
        string='Branch',
        default='(Empty)',
        help='Branch or machine identifier (e.g., Phan Thiet - May 1)'
    )

    # Status
    status = fields.Selection([
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('confirmed', 'Confirmed'),
        ('cancelled', 'Cancelled'),
        ('failed', 'Failed'),
        ('expired', 'Expired'),
    ], string='Status', required=True, default='pending', index=True, tracking=True)

    # SePay Info
    qr_url = fields.Char(
        string='QR URL',
        help='QR code URL for payment'
    )
    bank_account = fields.Char(
        string='Bank Account',
        help='Bank account number'
    )
    bank_code = fields.Char(
        string='Bank Code',
        help='Bank code'
    )

    # SePay Response
    sepay_transaction_id = fields.Char(
        string='SePay Transaction ID',
        help='Transaction ID from SePay'
    )
    sepay_reference = fields.Char(
        string='SePay Reference',
        help='Reference number from SePay'
    )
    sepay_transaction_content = fields.Char(
        string='Transaction Content',
        help='Transaction content from SePay'
    )

    # PayPal Response
    paypal_order_id = fields.Char(
        string='PayPal Order ID',
        help='Order ID from PayPal'
    )
    paypal_capture_id = fields.Char(
        string='PayPal Capture ID',
        help='Capture ID from PayPal after payment completion'
    )
    paypal_payer_email = fields.Char(
        string='Payer Email',
        help='Email of PayPal payer'
    )
    paypal_redirect_url = fields.Char(
        string='PayPal Redirect URL',
        help='URL to redirect user to PayPal approval page'
    )
    amount_usd = fields.Float(
        string='Amount (USD)',
        digits=(16, 4),
        help='Transaction amount in USD (for PayPal)'
    )

    # ACB Pay Response
    acb_trace_number = fields.Char(
        string='ACB Trace Number',
        help='Trace number from ACB QR creation'
    )
    acb_order_id = fields.Char(
        string='ACB Order ID',
        help='Order ID sent to ACB'
    )
    acb_virtual_account = fields.Char(
        string='ACB Virtual Account',
        help='Virtual account number for this transaction'
    )
    acb_qr_data = fields.Text(
        string='ACB QR Data',
        help='Raw QR data from ACB response'
    )

    # VNPay Response
    vnpay_redirect_url = fields.Char(
        string='VNPay Redirect URL',
        help='URL to redirect user to VNPay checkout page'
    )
    vnpay_transaction_no = fields.Char(
        string='VNPay Transaction No',
        help='Transaction number from VNPay (vnp_TransactionNo)'
    )
    vnpay_bank_code = fields.Char(
        string='VNPay Bank Code',
        help='Bank/card type used by customer (vnp_BankCode)'
    )
    vnpay_card_type = fields.Char(
        string='VNPay Card Type',
        help='Payment method used: ATM, QRCODE, INTCARD, etc. (vnp_CardType)'
    )
    vnpay_response_code = fields.Char(
        string='VNPay Response Code',
        help='Response code from VNPay (00 = success)'
    )
    vnpay_pay_date = fields.Char(
        string='VNPay Pay Date',
        help='Raw payment timestamp from VNPay (yyyyMMddHHmmss)'
    )

    # Cash Info
    cash_collected_by = fields.Many2one(
        'res.users',
        string='Cash Collected By',
        readonly=True,
        help='User who confirmed the cash payment in Odoo'
    )

    # Reconciliation
    reconciliation_status = fields.Selection([
        ('waiting', 'Waiting'),
        ('matched', 'Matched'),
        ('updated', 'Updated'),
        ('review', 'Review'),
        ('bank_data', 'Bank Data'),
    ], string='Reconciliation', default='waiting', tracking=True)
    reconciliation_data = fields.Text(
        string='Reconciliation Data',
        help='Raw JSON data from ACB daily webhook (API 3)'
    )

    # Dates
    confirmed_at = fields.Datetime(
        string='Confirmed At',
        readonly=True,
        help='When payment was confirmed'
    )
    expired_at = fields.Datetime(
        string='Expired At',
        compute='_compute_expired_at',
        store=True,
        help='Transaction expiration time (1 hour after creation)'
    )

    # API Request Info (for logging)
    request_origin = fields.Char(
        string='Request Origin',
        help='Origin URL of the API request'
    )
    request_ip = fields.Char(
        string='Request IP',
        help='IP address of the API request'
    )

    # QR Image render
    qr_image_preview = fields.Html(
        string='QR Code',
        compute='_compute_qr_image_preview',
        store=False,
        sanitize=False,
    )

    # Computed
    is_expired = fields.Boolean(
        string='Is Expired',
        compute='_compute_is_expired',
        store=False,
        help='Whether transaction has expired'
    )

    # create_date is stored in UTC, which makes a plain domain on it select the
    # wrong day for anyone east of Greenwich. This is the same date read in the
    # user timezone, so the Today / Yesterday filters mean what they say.
    create_date_local = fields.Date(
        string='Created On', compute='_compute_create_date_local',
        search='_search_create_date_local')

    _transaction_id_unique = models.Constraint(
        'unique(transaction_id)',
        'Transaction ID must be unique!',
    )

    @api.depends('create_date')
    def _compute_create_date_local(self):
        for record in self:
            record.create_date_local = fields.Datetime.context_timestamp(
                record, record.create_date).date() if record.create_date else False

    def _search_create_date_local(self, operator, value):
        """Turn a local calendar day into the UTC window it really covers"""
        tz = pytz.timezone(self.env.context.get('tz') or self.env.user.tz or 'UTC')

        def boundary(day, end_of_day=False):
            naive = datetime.combine(day, time.max if end_of_day else time.min)
            return fields.Datetime.to_string(
                tz.localize(naive).astimezone(pytz.utc).replace(tzinfo=None))

        # Odoo 19 hands '=' / '!=' over as 'in' / 'not in' with a set of days
        if operator in ('in', 'not in'):
            windows = [['&'] + self._search_create_date_local('=', day) for day in value]
            domain = ['|'] * (len(windows) - 1) + [term for window in windows for term in window] \
                if windows else [('id', '=', False)]
            return domain if operator == 'in' else ['!'] + domain
        day = fields.Date.to_date(value)
        if operator == '=':
            return [('create_date', '>=', boundary(day)),
                    ('create_date', '<=', boundary(day, end_of_day=True))]
        if operator in ('>=', '>'):
            return [('create_date', operator, boundary(day, end_of_day=(operator == '>')))]
        if operator in ('<=', '<'):
            return [('create_date', operator, boundary(day, end_of_day=(operator == '<=')))]
        raise ValidationError(
            _("Operator %s is not supported on the creation date filter.") % operator)

    @api.depends('create_date')
    def _compute_expired_at(self):
        """Compute expiration time (1 hour after creation)"""
        for record in self:
            if record.create_date:
                record.expired_at = record.create_date + timedelta(hours=1)
            else:
                record.expired_at = False

    @api.depends('qr_url')
    def _compute_qr_image_preview(self):
        for record in self:
            if record.qr_url:
                record.qr_image_preview = f'''
                    <div>
                        <img src="{record.qr_url}" style="max-width: 250px; max-height: 250px; border: 1px solid #ddd; border-radius: 8px; padding: 4px;"/>
                        <br/>
                        <button class="btn btn-sm btn-outline-primary mt-2"
                            onclick="navigator.clipboard.writeText(this.closest('[name=qr_image_preview]').querySelector('img').src).then(() => {{
                                const btn = this; btn.textContent = 'Copied!';
                                setTimeout(() => btn.textContent = 'Copy URL', 1500);
                            }})">
                            Copy URL
                        </button>
                    </div>
                '''
            else:
                record.qr_image_preview = False

    @api.depends('expired_at', 'status')
    def _compute_is_expired(self):
        """Check if transaction is expired"""
        now = fields.Datetime.now()
        for record in self:
            if record.status in ('pending', 'processing') and record.expired_at:
                record.is_expired = now > record.expired_at
            else:
                record.is_expired = False

    @api.constrains('amount')
    def _check_amount(self):
        """Validate amount"""
        for record in self:
            if record.amount <= 0:
                raise ValidationError(_('Amount must be greater than 0'))
            if record.amount > 500000000:  # Max 500 million VND
                raise ValidationError(_('Amount exceeds maximum allowed (500,000,000 VND)'))

    @api.model
    def generate_transaction_id(self, prefix):
        """
        Generate unique transaction ID
        Format: {prefix}{random_10_chars}
        """
        chars = string.ascii_uppercase + string.digits
        random_part = ''.join(random.choices(chars, k=10))
        transaction_id = f"{prefix}{random_part}"

        # Ensure uniqueness
        exists = self.search([('transaction_id', '=', transaction_id)], limit=1)
        if exists:
            # Retry if collision (very unlikely)
            return self.generate_transaction_id(prefix)

        return transaction_id

    def mark_as_confirmed(self, sepay_data=None):
        """Mark transaction as confirmed (SePay)"""
        self.ensure_one()
        vals = {
            'status': 'confirmed',
            'confirmed_at': fields.Datetime.now(),
        }
        if sepay_data:
            vals.update({
                'sepay_transaction_id': sepay_data.get('id'),
                'sepay_reference': sepay_data.get('reference_number'),
                'sepay_transaction_content': sepay_data.get('transaction_content'),
            })
        self.write(vals)

    def mark_as_confirmed_paypal(self, paypal_data=None):
        """Mark transaction as confirmed (PayPal)"""
        self.ensure_one()
        vals = {
            'status': 'confirmed',
            'confirmed_at': fields.Datetime.now(),
        }
        if paypal_data:
            vals.update({
                'paypal_order_id': paypal_data.get('order_id'),
                'paypal_capture_id': paypal_data.get('capture_id'),
                'paypal_payer_email': paypal_data.get('payer_email'),
            })
        self.write(vals)

    def mark_as_confirmed_vnpay(self, vnpay_data=None):
        """Mark transaction as confirmed (VNPay)"""
        self.ensure_one()
        vals = {
            'status': 'confirmed',
            'confirmed_at': fields.Datetime.now(),
        }
        if vnpay_data:
            vals.update({
                'vnpay_transaction_no': vnpay_data.get('transaction_no'),
                'vnpay_bank_code': vnpay_data.get('bank_code'),
                'vnpay_card_type': vnpay_data.get('card_type'),
                'vnpay_response_code': vnpay_data.get('response_code'),
                'vnpay_pay_date': vnpay_data.get('pay_date'),
            })
        self.write(vals)

    def mark_as_confirmed_acb(self, acb_data=None):
        """Mark transaction as confirmed (ACB Pay)"""
        self.ensure_one()
        vals = {
            'status': 'confirmed',
            'confirmed_at': fields.Datetime.now(),
        }
        if acb_data:
            vals.update({
                'acb_trace_number': acb_data.get('traceNumber'),
                'acb_order_id': acb_data.get('orderId'),
                'acb_virtual_account': acb_data.get('virtualAccount'),
            })
        self.write(vals)

    def _get_acb_token(self):
        """Get ACB Bearer token via OAuth2 (reusable from transaction model)"""
        pm = self.payment_method_id
        token_url = pm.acb_token_url or f"{pm.provider_host}/acb/open/iam/id/v1/auth/realms/soba/protocol/openid-connect/token"
        auth_str = base64.b64encode(
            f"{pm.provider_account_id}:{pm.provider_secret}".encode()
        ).decode()

        response = requests.post(
            token_url,
            headers={
                'Authorization': f'Basic {auth_str}',
                'Accept': 'application/json',
                'Content-Type': 'application/x-www-form-urlencoded',
            },
            data={
                'client_id': pm.provider_account_id,
                'client_secret': pm.provider_secret,
                'grant_type': 'client_credentials',
                'scope': 'soba-api',
            },
            timeout=30
        )
        if response.status_code not in (200, 201):
            raise UserError(_('Could not get ACB token: %s') % response.status_code)
        data = response.json()
        access_token = data.get('access_token', '')
        if not access_token:
            raise UserError(_('ACB token is empty'))
        return f"Bearer {access_token}"

    def _get_acb_headers(self, token):
        """Build common ACB API headers"""
        pm = self.payment_method_id
        return {
            'Authorization': token,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'X-Client-ID': pm.provider_account_id,
            'X-Owner-Number': pm.acb_owner_number,
            'X-Request-ID': str(uuid.uuid4()),
            'X-Service': 'QRPAYMENT',
            'X-Owner-Type': 'ORG',
            'X-Provider-ID': pm.acb_provider_id,
        }

    def action_query_acb_status(self):
        """Query ACB for transaction status (API 4) and show result popup"""
        self.ensure_one()
        if self.payment_method_id.payment_provider != 'acbpay':
            raise UserError(_('This action is only available for ACB Pay transactions.'))
        if not self.acb_trace_number:
            raise UserError(_('No ACB trace number found for this transaction.'))

        try:
            token = self._get_acb_token()
            headers = self._get_acb_headers(token)
            request_id = str(uuid.uuid4())

            url = f"{self.payment_method_id.provider_host}/acb/open/payments/qr-payment/v1/retrieve"
            params = {
                'traceNumber': self.acb_trace_number,
                'fromDate': (self.create_date - timedelta(days=1)).strftime('%Y-%m-%d') if self.create_date else (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d'),
                'toDate': datetime.now().strftime('%Y-%m-%d'),
            }
            if self.acb_order_id:
                params['orderId'] = self.acb_order_id
            if self.payment_method_id.acb_merchant_id:
                params['merchantId'] = self.payment_method_id.acb_merchant_id

            _logger.info(f"ACB query API4: url={url}, params={params}")
            response = requests.get(url, headers=headers, params=params, timeout=30)
            raw_text = response.text
            _logger.info(f"ACB query API4 response: {response.status_code} {raw_text[:1000]}")

            if response.status_code != 200:
                wizard = self.env['isd_payment.acb_query_wizard'].create({
                    'transaction_id': self.id,
                    'transaction_name': self.transaction_id,
                    'query_success': False,
                    'error_message': f'ACB API error: {response.status_code} - {raw_text[:200]}',
                    'raw_response': raw_text,
                })
            else:
                data = response.json()
                resp_status = data.get('responseStatus', {})
                resp_code = resp_status.get('responseCode', '')
                resp_body = data.get('responseBody', {})

                if resp_code != '00000000':
                    wizard = self.env['isd_payment.acb_query_wizard'].create({
                        'transaction_id': self.id,
                        'transaction_name': self.transaction_id,
                        'query_success': False,
                        'error_message': f"{resp_code}: {resp_status.get('responseMessage', '')}",
                        'raw_response': json.dumps(data, indent=2, ensure_ascii=False),
                    })
                else:
                    # Parse order data - could be in responseBody directly or in orders[]
                    order = resp_body
                    if 'orders' in resp_body and resp_body['orders']:
                        order = resp_body['orders'][0]

                    wizard = self.env['isd_payment.acb_query_wizard'].create({
                        'transaction_id': self.id,
                        'transaction_name': self.transaction_id,
                        'query_success': True,
                        'acb_status': order.get('status', ''),
                        'acb_amount': order.get('amount', 0),
                        'acb_trace_number': order.get('traceNumber', ''),
                        'acb_order_id': order.get('orderId', ''),
                        'acb_virtual_account': order.get('virtualAccount', ''),
                        'acb_merchant_id': order.get('merchantId', ''),
                        'acb_terminal_id': order.get('terminalId', ''),
                        'acb_beneficiary_name': order.get('beneficiaryName', ''),
                        'raw_response': json.dumps(data, indent=2, ensure_ascii=False),
                    })

        except requests.Timeout:
            wizard = self.env['isd_payment.acb_query_wizard'].create({
                'transaction_id': self.id,
                'transaction_name': self.transaction_id,
                'query_success': False,
                'error_message': 'ACB API timeout',
                'raw_response': '',
            })
        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error querying ACB transaction")
            wizard = self.env['isd_payment.acb_query_wizard'].create({
                'transaction_id': self.id,
                'transaction_name': self.transaction_id,
                'query_success': False,
                'error_message': str(e),
                'raw_response': '',
            })

        return {
            'type': 'ir.actions.act_window',
            'name': _('ACB Transaction Status - %s') % self.transaction_id,
            'res_model': 'isd_payment.acb_query_wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'views': [(self.env.ref('isd_payment.view_acb_query_wizard_form').id, 'form')],
        }

    def action_cancel_acb_qr(self):
        """Show confirmation dialog before cancelling ACB QR (API 5)"""
        self.ensure_one()
        if self.payment_method_id.payment_provider != 'acbpay':
            raise UserError(_('This action is only available for ACB Pay transactions.'))
        if not self.acb_trace_number:
            raise UserError(_('No ACB trace number found for this transaction.'))
        if self.status == 'confirmed':
            raise UserError(_('Cannot cancel a confirmed transaction.'))
        if self.status == 'cancelled':
            raise UserError(_('Transaction is already cancelled.'))

        # Show confirmation wizard
        wizard = self.env['isd_payment.acb_cancel_confirm'].create({
            'transaction_id': self.id,
            'transaction_name': self.transaction_id,
            'amount': self.amount,
            'acb_trace_number': self.acb_trace_number,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cancel QR Code - %s') % self.transaction_id,
            'res_model': 'isd_payment.acb_cancel_confirm',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'views': [(self.env.ref('isd_payment.view_acb_cancel_confirm_form').id, 'form')],
        }

    def _do_cancel_acb_qr(self):
        """Actually cancel the QR code on ACB (API 5) — called after confirmation"""
        self.ensure_one()
        try:
            token = self._get_acb_token()
            headers = self._get_acb_headers(token)
            request_id = headers['X-Request-ID']

            url = f"{self.payment_method_id.provider_host}/acb/open/payments/qr-payment/v1/cancellation"
            body = {
                'requestTrace': request_id,
                'requestDateTime': datetime.now().strftime('%Y-%m-%dT%H:%M:%S.000+0700'),
                'requestParameters': {
                    'traceNumber': self.acb_trace_number,
                    'orderId': self.acb_order_id or self.transaction_id[:13],
                    'amount': int(self.amount),
                },
            }

            _logger.info(f"ACB cancel API5: url={url}, body={json.dumps(body)}")
            response = requests.delete(url, headers=headers, json=body, timeout=30)
            raw_text = response.text
            _logger.info(f"ACB cancel API5 response: {response.status_code} {raw_text[:1000]}")

            if response.status_code != 200:
                wizard = self.env['isd_payment.acb_cancel_wizard'].create({
                    'transaction_id': self.id,
                    'transaction_name': self.transaction_id,
                    'cancel_success': False,
                    'error_message': f'ACB API error: {response.status_code} - {raw_text[:200]}',
                    'raw_response': raw_text,
                })
            else:
                data = response.json()
                resp_status = data.get('responseStatus', {})
                resp_code = resp_status.get('responseCode', '')
                resp_body = data.get('responseBody', {})

                if resp_code != '00000000':
                    wizard = self.env['isd_payment.acb_cancel_wizard'].create({
                        'transaction_id': self.id,
                        'transaction_name': self.transaction_id,
                        'cancel_success': False,
                        'error_message': f"{resp_code}: {resp_status.get('responseMessage', '')}",
                        'raw_response': json.dumps(data, indent=2, ensure_ascii=False),
                    })
                else:
                    # Success — update local transaction status
                    self.write({'status': 'cancelled'})
                    wizard = self.env['isd_payment.acb_cancel_wizard'].create({
                        'transaction_id': self.id,
                        'transaction_name': self.transaction_id,
                        'cancel_success': True,
                        'acb_status': resp_body.get('status', 'SUCCESS'),
                        'raw_response': json.dumps(data, indent=2, ensure_ascii=False),
                    })

        except requests.Timeout:
            wizard = self.env['isd_payment.acb_cancel_wizard'].create({
                'transaction_id': self.id,
                'transaction_name': self.transaction_id,
                'cancel_success': False,
                'error_message': 'ACB API timeout',
                'raw_response': '',
            })
        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error cancelling ACB QR")
            wizard = self.env['isd_payment.acb_cancel_wizard'].create({
                'transaction_id': self.id,
                'transaction_name': self.transaction_id,
                'cancel_success': False,
                'error_message': str(e),
                'raw_response': '',
            })

        return {
            'type': 'ir.actions.act_window',
            'name': _('Cancel QR Result - %s') % self.transaction_id,
            'res_model': 'isd_payment.acb_cancel_wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'views': [(self.env.ref('isd_payment.view_acb_cancel_wizard_form').id, 'form')],
        }

    def action_view_reconciliation_data(self):
        """Show reconciliation JSON data in a popup"""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Reconciliation Data - %s') % self.transaction_id,
            'res_model': 'isd_payment.transaction',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
            'views': [(self.env.ref('isd_payment.view_isd_payment_transaction_recon_popup').id, 'form')],
        }

    def mark_as_confirmed_cash(self, collected_by=None):
        """Mark transaction as confirmed (Cash collected by hand)"""
        self.ensure_one()
        vals = {
            'status': 'confirmed',
            'confirmed_at': fields.Datetime.now(),
        }
        if collected_by:
            vals['cash_collected_by'] = collected_by.id
        self.write(vals)

    def action_confirm_cash(self):
        """Confirm a cash payment from Odoo (staff received the money)"""
        for record in self:
            if record.payment_method_id.payment_provider != 'cash':
                raise UserError(_('This action is only available for Cash transactions.'))
            if record.status == 'confirmed':
                raise UserError(_('Transaction is already confirmed.'))
            if record.status in ('cancelled', 'expired'):
                raise UserError(_('Cannot confirm a %s transaction.') % record.status)
            record.mark_as_confirmed_cash(collected_by=self.env.user)
        return True

    @api.model
    def _normalize_code(self, value):
        """Banks drop punctuation from a transfer content, so TEST_ABC123 comes
        back as TESTABC123. Comparing both sides stripped and upper-cased is the
        only way a prefix with a separator can ever match."""
        return re.sub(r'[^A-Za-z0-9]', '', value or '').upper()

    @api.model
    def find_by_reference(self, texts, payment_method=None, days=30):
        """Find the transaction a bank reference points at.

        The code is looked for anywhere inside the normalised text, because banks
        also glue it to their own references (MOMO123TESTABC123MOMO).
        """
        haystack = self._normalize_code(' '.join(str(t or '') for t in texts))
        if len(haystack) < 6:
            return self.browse()

        # A code of five characters or less would match half the table by accident
        query = """
            SELECT id
              FROM isd_payment_transaction
             WHERE create_date > (now() AT TIME ZONE 'UTC') - make_interval(days => %s)
               AND length(regexp_replace(upper(transaction_id), '[^A-Z0-9]', '', 'g')) >= 6
               AND position(regexp_replace(upper(transaction_id), '[^A-Z0-9]', '', 'g') in %s) > 0
        """
        params = [days, haystack]
        if payment_method:
            query += " AND payment_method_id = %s"
            params.append(payment_method.id)
        query += " ORDER BY create_date DESC LIMIT 1"

        self.env.cr.execute(query, params)
        row = self.env.cr.fetchone()
        return self.browse(row[0]) if row else self.browse()

    @api.model
    def sepay_confirm_from_payload(self, payment_method, payload, tag='SePay'):
        """Match one SePay transfer to a transaction of ours and confirm it.

        `payload` uses the webhook field names; the pull API returns different ones,
        so its caller normalises first. Returns True when something was confirmed.
        """
        if (payload.get('transferType') or 'in').lower() != 'in':
            _logger.info("[%s] skipping outgoing transfer id=%s", tag, payload.get('id'))
            return False

        # Our transaction id travels in the QR `des`, so it lands in the content.
        # `code` holds it directly when SePay is set to extract a payment code.
        texts = [payload.get(k) for k in ('code', 'content', 'description', 'referenceCode')]
        transaction = self.sudo().find_by_reference(texts)

        if not transaction:
            _logger.warning("[%s] transaction not found in: %s", tag,
                            self._normalize_code(' '.join(str(t or '') for t in texts))[:200])
            return False

        if transaction.payment_method_id != payment_method:
            # One SePay account can serve several methods, so this is worth seeing
            _logger.info("[%s] %s belongs to method %s, not the one that authenticated",
                         tag, transaction.transaction_id, transaction.payment_method_id.name)

        if transaction.status == 'confirmed':
            _logger.info("[%s] %s already confirmed, skipping", tag, transaction.transaction_id)
            return False

        # Underpaying must not confirm an order; paying more is the customer's problem
        transfer_amount = float(payload.get('transferAmount') or 0)
        if transfer_amount + 1 < transaction.amount:
            _logger.warning(
                "[%s] %s received %s but expected %s, leaving it pending",
                tag, transaction.transaction_id, transfer_amount, transaction.amount)
            return False

        transaction.mark_as_confirmed({
            'id': payload.get('id'),
            'reference_number': payload.get('referenceCode'),
            'transaction_content': payload.get('content'),
        })
        _logger.info("[%s] confirmed transaction %s", tag, transaction.transaction_id)
        return True

    def mark_as_confirmed_manually(self, confirmed_by=None, reason=None):
        """Confirm a transaction a human verified outside the gateway.

        Used when staff can see the money arrived but the gateway never told us.
        The provider fields stay empty on purpose: nothing came back from it.
        """
        for record in self:
            if record.status == 'confirmed':
                continue
            vals = {
                'status': 'confirmed',
                'confirmed_at': fields.Datetime.now(),
            }
            if confirmed_by and record.payment_provider == 'cash':
                vals['cash_collected_by'] = confirmed_by.id
            record.write(vals)
            _logger.info(
                "Transaction %s confirmed manually by %s%s",
                record.transaction_id,
                confirmed_by.name if confirmed_by else 'system',
                (": %s" % reason) if reason else '')
        return True

    def change_amount(self, amount):
        """Re-price a transaction nobody has paid yet.

        Returns True once the transaction asks for `amount`, False when it
        cannot be moved and the caller has to cancel it and open a new one.

        Whether a re-price is possible belongs to the provider, not to the
        caller. A SePay QR is a URL this Odoo builds, so it can be rebuilt
        around the new amount and keep the same reference, which is what the
        bank matches on. Everything else hands the customer something the
        provider issued - an ACB QR against a trace number, a PayPal or VNPay
        link signed with the amount - and none of those follow a number we
        change here, so they say no rather than leave the customer holding a
        code for the old price.
        """
        self.ensure_one()
        if not amount or amount <= 0:
            return False
        if self.status not in ('pending', 'processing'):
            return False

        vals = {'amount': amount}
        if self.currency == 'usd':
            vals['amount_usd'] = amount

        provider = self.payment_method_id.payment_provider
        if provider == 'sepay' and self.qr_url:
            vals['qr_url'] = self.payment_method_id.generate_qr_url(
                self.transaction_id, amount)
        elif self.qr_url or self.paypal_redirect_url or self.vnpay_redirect_url:
            # Something was handed to the customer with the old amount in it
            return False

        self.sudo().write(vals)
        _logger.info(
            "Transaction %s re-priced to %s", self.transaction_id, amount)
        return True

    def mark_as_cancelled(self, reason=None):
        """Cancel a transaction that is not expected to be paid any more.

        Only ACB hands out a QR on the provider side that we can revoke. For the
        other providers the old QR or link stays payable, so a webhook may still
        confirm this transaction later — that is logged in write().
        """
        for record in self:
            if record.status == 'confirmed':
                raise UserError(_('Cannot cancel a confirmed transaction.'))
            if record.status == 'cancelled':
                continue

            if record.payment_provider == 'acbpay' and record.acb_trace_number:
                # Swallows its own errors and returns a result wizard action
                record._do_cancel_acb_qr()

            if record.status != 'cancelled':
                record.write({'status': 'cancelled'})

            _logger.info(
                "Transaction %s cancelled%s",
                record.transaction_id, (": %s" % reason) if reason else "")
        return True

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)

        # ACB daily reconciliation creates a transaction that is confirmed from
        # birth, for money that arrived under a reference we never issued.
        # write() never runs for it, so it would otherwise tell nobody.
        born_confirmed = records.filtered(lambda r: r.status == 'confirmed')
        if born_confirmed:
            born_confirmed._on_confirmed()
            for record in born_confirmed:
                record._notify_webhook('transaction.confirmed')
        return records

    def write(self, vals):
        new_status = vals.get('status')
        changed = self.browse()
        if new_status:
            for record in self:
                if record.status == new_status:
                    continue
                if new_status == 'confirmed' and record.status == 'cancelled':
                    _logger.warning(
                        "Transaction %s was paid after being cancelled "
                        "(an old QR code or payment link was used)",
                        record.transaction_id)
                changed |= record

        res = super().write(vals)

        if changed:
            confirmed = changed.filtered(lambda r: r.status == 'confirmed')
            if confirmed:
                confirmed._on_confirmed()
            # Every status change goes out, so a waiting page can also be told
            # the QR expired or was cancelled, not only that it was paid
            for record in changed:
                record._notify_webhook('transaction.%s' % record.status)
        return res

    def _on_confirmed(self):
        """A transaction just became confirmed, whichever path confirmed it.

        The single place anything inside this Odoo that cares about a payment
        landing can hook into: a gateway webhook, a poll, a manual confirmation,
        all end up here.
        """
        return True

    def _webhook_payload(self, event='transaction.confirmed'):
        """What the outbound webhook sends. Other modules extend it."""
        self.ensure_one()
        return {
            'event': event,
            'transaction_id': self.transaction_id,
            'status': self.status,
            'amount': self.amount,
            'branch': self.branch or '',
            'confirmed_at': fields.Datetime.to_string(self.confirmed_at) or '',
            'reference': self.sepay_reference or self.acb_trace_number or '',
            'payment_method': {
                'id': self.payment_method_id.id,
                'name': self.payment_method_id.name or '',
                'type': self.payment_method_id.payment_provider or '',
            },
        }

    def _notify_webhook(self, event='transaction.confirmed'):
        """Tell an outside system what happened to this transaction.

        Sent after the commit, so a slow or unreachable endpoint can neither
        roll back the confirmation nor hold up the gateway waiting on us.
        """
        self.ensure_one()
        url = (self.payment_method_id.webhook_url or '').strip()
        if not url:
            return

        payload = self._webhook_payload(event)
        secret = self.payment_method_id.webhook_secret or ''
        method_id = self.payment_method_id.id
        transaction_id = self.transaction_id
        registry = self.env.registry

        def deliver():
            body = json.dumps(payload, default=str)
            headers = {
                'Content-Type': 'application/json',
                'X-ISD-Event': payload['event'],
            }
            if secret:
                headers['X-ISD-Signature'] = hmac.new(
                    secret.encode(), body.encode(), hashlib.sha256).hexdigest()

            status, error = 'done', None
            try:
                response = requests.post(url, data=body, headers=headers, timeout=10)
                _logger.info("[Webhook out] %s -> %s %s",
                             transaction_id, url, response.status_code)
                if response.status_code >= 300:
                    status, error = 'error', 'HTTP %s: %s' % (
                        response.status_code, response.text[:500])
            except Exception as e:
                _logger.exception("[Webhook out] %s -> %s failed", transaction_id, url)
                status, error = 'error', str(e)

            # Own cursor: the request that triggered this is already committed
            try:
                with registry.cursor() as cr:
                    api.Environment(cr, SUPERUSER_ID, {})['isd_payment.webhook_log'].create({
                        'payment_method_id': method_id,
                        'request_code': 'OUTBOUND_%s' % payload['event'].split('.')[-1].upper(),
                        'request_trace': url,
                        'raw_body': body,
                        'transaction_count': 1,
                        'processed_count': 1 if status == 'done' else 0,
                        'status': status,
                        'error_message': error,
                        'processed_at': fields.Datetime.now(),
                    })
            except Exception:
                _logger.exception("[Webhook out] could not log the delivery")

        self.env.cr.postcommit.add(deliver)

    def mark_as_failed(self):
        """Mark transaction as failed"""
        self.ensure_one()
        self.write({'status': 'failed'})

    def mark_as_processing(self):
        """Mark transaction as processing"""
        self.ensure_one()
        if self.status != 'processing':
            self.write({'status': 'processing'})

    def mark_as_expired(self):
        """Mark transaction as expired"""
        self.ensure_one()
        if self.status != 'expired':
            self.write({'status': 'expired'})

    @api.model
    def cron_expire_old_transactions(self):
        """
        Cron job to mark expired transactions
        Run every 1 hour
        """
        now = fields.Datetime.now()
        expired_transactions = self.search([
            ('status', 'in', ('pending', 'processing')),
            ('expired_at', '<', now),
        ])
        expired_transactions.write({'status': 'expired'})
        return True
