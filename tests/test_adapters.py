import unittest

from bs4 import BeautifulSoup

from adapters import dashery_cards, dashery_next, dashery_product, detect
from app import extract


class AdapterTests(unittest.TestCase):
    def test_detect_platforms_and_malformed_url(self):
        self.assertEqual(detect(BeautifulSoup('<html></html>', 'html.parser'), 'https://shop.dashery.com/'), 'Dashery')
        self.assertEqual(
            detect(BeautifulSoup('<script src="https://cdn.shopify.com/s.js"></script>', 'html.parser'), 'https://x.com'),
            'Shopify',
        )
        self.assertEqual(
            detect(BeautifulSoup('<div class="woocommerce"></div>', 'html.parser'), 'https://x.com'),
            'WooCommerce',
        )
        self.assertEqual(
            detect(BeautifulSoup('<script type="text/x-magento-init"></script>', 'html.parser'), 'https://x.com'),
            'Magento',
        )
        self.assertEqual(
            detect(BeautifulSoup('<script src="https://cdn11.bigcommerce.com/a.js"></script>', 'html.parser'), 'https://x.com'),
            'BigCommerce',
        )
        self.assertEqual(detect(BeautifulSoup('<div>Plain</div>', 'html.parser'), 'https://x.com'), 'Generic')
        self.assertEqual(detect(BeautifulSoup('<div>Plain</div>', 'html.parser'), 'http://[::1'), 'Generic')

    def test_json_ld_aggregate_offer_variants_and_og_fallback(self):
        html = """
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "Product",
          "name": "Graphic Tee",
          "description": "<p>Soft <b>cotton</b></p>",
          "brand": {"name": "Studio"},
          "offers": [
            {"@type": "AggregateOffer", "lowPrice": "18.00", "highPrice": "25.00"},
            {
              "@type": "Offer",
              "price": "20.00",
              "priceCurrency": "USD",
              "availability": "https://schema.org/InStock",
              "sku": "GT-1"
            }
          ],
          "hasVariant": [
            {"name": "Graphic Tee Large", "sku": "GT-L", "offers": {"price": "22.00", "priceCurrency": "USD"}}
          ]
        }
        </script>
        <a href="/products/other">Other</a>
        """
        rows, links = extract(html, 'https://store.example.com/products/tee')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['description'], 'Soft cotton')
        self.assertEqual(rows[0]['brand'], 'Studio')
        self.assertEqual(rows[1]['sku'], 'GT-L')
        self.assertIn('https://store.example.com/products/other', links)

        og_html = """
        <html><head>
          <meta property="og:type" content="product">
          <meta property="og:title" content="OG Mug">
          <meta property="og:description" content="Ceramic">
          <meta property="og:image" content="/mug.jpg">
          <meta property="product:price:amount" content="14.99">
          <meta property="product:price:currency" content="USD">
          <meta property="product:availability" content="instock">
        </head></html>
        """
        og_rows, _ = extract(og_html, 'https://store.example.com/mug')
        self.assertEqual(len(og_rows), 1)
        self.assertEqual(og_rows[0]['source'], 'Generic / open-graph')
        self.assertEqual(og_rows[0]['price'], '14.99')

    def test_multiple_microdata_products_bind_correctly(self):
        html = """
        <div itemscope itemtype="https://schema.org/Product">
          <span itemprop="name">First</span>
          <meta itemprop="price" content="10.00">
        </div>
        <div itemscope itemtype="https://schema.org/Product">
          <span itemprop="name">Second</span>
          <meta itemprop="price" content="20.00">
        </div>
        """
        rows, _ = extract(html, 'https://store.example.com/list')
        self.assertEqual([(r['title'], r['price']) for r in rows], [('First', '10.00'), ('Second', '20.00')])

    def test_dashery_detail_cards_and_pagination(self):
        detail_html = """
        <html><head>
          <title>Cool Cat | Store</title>
          <meta property="og:type" content="product">
          <meta property="og:description" content="Cat art">
          <meta property="og:price:amount" content="24.00">
          <meta property="og:price:currency" content="USD">
        </head><body>
          <picture>
            <source srcset="https://images.teepublic.com/derived/production/designs/1/2/i_m:blank,q_90.webp 1x">
            <img class="mockup_front jsProductMainImage" src="https://images.teepublic.com/derived/production/designs/1/2/i_p:wmk.jpg">
          </picture>
        </body></html>
        """
        soup = BeautifulSoup(detail_html, 'html.parser')
        detail_items = list(dashery_product(soup, 'https://shop.dashery.com/hoodie/123-cool-cat'))
        self.assertEqual(len(detail_items), 1)
        self.assertEqual(detail_items[0][0]['name'], 'Cool Cat – Hoodie')
        self.assertIn('/i_m:', detail_items[0][0]['image'])

        listing_html = """
        <div class="tp-design-tile" data-currency-code="USD">
          <a class="tp-design-tile__title_link" href="/products/99-retro-tee">Retro Tee</a>
          <a data-image-type="mockup"><picture><img src="https://images.teepublic.com/derived/production/designs/9/9/i_m:x.jpg"></picture></a>
          <div class="tp-design-tile__pricing"><span class="tp-design-tile__price--sale">US $16.50</span></div>
          <div class="tp-design-tile__seo-description">Description: Vintage print</div>
        </div>
        <nav class="pagination"><a rel="next" href="/products?page=2&utm_source=test">Next</a></nav>
        """
        list_soup = BeautifulSoup(listing_html, 'html.parser')
        cards = list(dashery_cards(list_soup, 'https://shop.dashery.com/products'))
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0][0]['description'], 'Vintage print')
        self.assertEqual(cards[0][1]['price'], '16.50')
        self.assertEqual(
            dashery_next(list_soup, 'https://shop.dashery.com/products'),
            ['https://shop.dashery.com/products?page=2'],
        )
