"""Synthetic provider responses that follow the documented shapes."""

NS = ('xmlns="http://www.elsevier.com/xml/svapi/article/dtd" xmlns:ce="http://www.elsevier.com/xml/common/dtd" '
      'xmlns:ja="http://www.elsevier.com/xml/ja/dtd" xmlns:sb="http://www.elsevier.com/xml/common/struct-bib/dtd" '
      'xmlns:xocs="http://www.elsevier.com/xml/xocs/dtd" xmlns:mml="http://www.w3.org/1998/Math/MathML" '
      'xmlns:cals="http://www.elsevier.com/xml/common/cals/dtd" xmlns:dc="http://purl.org/dc/elements/1.1/" '
      'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/" xmlns:xlink="http://www.w3.org/1999/xlink"')
CORE = """<coredata><prism:doi>10.1016/j.test.2020.1</prism:doi><pii>S0000-0000(20)00001-1</pii>
<eid>1-s2.0-S0000000020000011</eid><dc:title>Synthetic article</dc:title><openaccess>{oa}</openaccess></coredata>"""
BODY = """<originalText><xocs:doc><xocs:serial-item><ja:article><ja:body>
<ce:floats><ce:table id="t0005"><ce:label>Table 1</ce:label><ce:caption><ce:simple-para>Scores</ce:simple-para></ce:caption>
<cals:tgroup cols="3"><cals:colspec colname="c1"/><cals:colspec colname="c2"/><cals:colspec colname="c3"/>
<cals:thead><cals:row><ce:entry>Model</ce:entry><ce:entry namest="c2" nameend="c3">AUC</ce:entry></cals:row></cals:thead>
<cals:tbody><cals:row><ce:entry morerows="1">A</ce:entry><ce:entry>0.91</ce:entry><ce:entry>0.88</ce:entry></cals:row>
<cals:row><ce:entry>0.92</ce:entry><ce:entry>0.89</ce:entry></cals:row></cals:tbody></cals:tgroup></ce:table></ce:floats>
<ce:sections><ce:section><ce:label>1</ce:label><ce:section-title>Introduction</ce:section-title><ce:para>Opening text.</ce:para></ce:section>
<ce:section><ce:label>2</ce:label><ce:section-title>Methods</ce:section-title><ce:para>We fit x<ce:sup>2</ce:sup>, see
<ce:cross-ref refid="t0005">Table 1</ce:cross-ref><ce:float-anchor refid="t0005"/>.</ce:para>
<ce:section><ce:label>2.1</ce:label><ce:section-title>Cohort</ce:section-title><ce:para><mml:math><mml:mfrac><mml:mi>a</mml:mi><mml:mi>b</mml:mi></mml:mfrac></mml:math></ce:para></ce:section></ce:section>
<ce:section><ce:label>3</ce:label><ce:section-title>Discussion</ce:section-title><ce:para>Good results.<ce:display><ce:textbox id="b1"><ce:textbox-body><ce:sections><ce:para>Boxed answer.</ce:para></ce:sections></ce:textbox-body></ce:textbox></ce:display></ce:para>
<ce:para><ce:enunciation><ce:label>Theorem 1</ce:label><ce:para>It holds.</ce:para></ce:enunciation></ce:para>
<ce:para>A limitation is the small sample.</ce:para></ce:section></ce:sections></ja:body>
<ja:tail><ce:bibliography><ce:bibliography-sec><ce:bib-reference><ce:label>[1]</ce:label><sb:reference><sb:contribution><sb:authors>
<sb:author><ce:given-name>A.</ce:given-name><ce:surname>Lee</ce:surname></sb:author></sb:authors><sb:title><sb:maintitle>Prior work</sb:maintitle></sb:title></sb:contribution>
<sb:host><sb:issue><sb:series><sb:title><sb:maintitle>J Test</sb:maintitle></sb:title></sb:series><sb:date>2018</sb:date></sb:issue><ce:doi>10.1000/ABC</ce:doi></sb:host></sb:reference></ce:bib-reference></ce:bibliography-sec></ce:bibliography></ja:tail>
</ja:article></xocs:serial-item></xocs:doc></originalText>"""


def elsevier(full: bool, oa: int = 0) -> bytes:
    return f"<full-text-retrieval-response {NS}>{CORE.format(oa=oa)}{BODY if full else ''}</full-text-retrieval-response>".encode()


def crossref(doi="10.1016/j.test.2020.1", title="Synthetic article", member="78", **kw) -> dict:
    return {"message": {"DOI": doi, "title": [title], "member": member, "issued": {"date-parts": [[2020, 3]]},
                        "author": [{"given": "Ada", "family": "Lovelace"}], "container-title": ["J Test"], "type": "journal-article", **kw}}
