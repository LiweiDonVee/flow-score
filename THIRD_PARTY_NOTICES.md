# Third-party notices

## Mumble Rhyme 0.3.2

Flow Score imports Mumble Rhyme's model, phonetics, profile and lyric service in the same Python process. Some operations can also invoke its CLI. The installation instructions obtain Mumble Rhyme separately from a fixed public commit. Its original code is licensed under GPL-3.0-or-later. [Pinned source](https://github.com/LiweiDonVee/mumble-rhyme/tree/addeb95e87b46f66241524b62b648169cfcffe1e) · [Upstream license](https://github.com/LiweiDonVee/mumble-rhyme/blob/addeb95e87b46f66241524b62b648169cfcffe1e/LICENSE) · [Upstream notices](https://github.com/LiweiDonVee/mumble-rhyme/blob/addeb95e87b46f66241524b62b648169cfcffe1e/THIRD_PARTY_NOTICES.md)

## Freestyle Prosody Extractor 0.1.1

The repository includes the extractor runtime under third_party. Copies or substantial portions must carry its original copyright notice and MIT license. Its voicing implementation adapts librosa code under the ISC license, whose copyright and permission notices must accompany copies of that code. The extractor source and its Python package carry both notices. [Extractor MIT license](https://github.com/LiweiDonVee/flow-score/blob/df2106e47aa9fbc78a73afd35a476340841ccb01/third_party/freestyle-prosody-extractor/LICENSE) · [librosa ISC notice](https://github.com/LiweiDonVee/flow-score/blob/df2106e47aa9fbc78a73afd35a476340841ccb01/third_party/freestyle-prosody-extractor/THIRD_PARTY_NOTICES.md)

## SoulX-Singer

Optional score singing invokes the separately installed upstream model via a local worker. Source and model weights retain the upstream Apache-2.0 terms. The pinned runtime and its upstream English reference examples are acquired separately. [Source and license](https://github.com/Soul-AILab/SoulX-Singer/tree/81aeb3ae772c70093c3de74dc23c92d983801ae4) · [Model card](https://huggingface.co/Soul-AILab/SoulX-Singer)

## Gemma 4 E2B and the local lyric adapter

The optional English-rap scorer uses the separately acquired `google/gemma-4-E2B` base model. Google and the Hugging Face model card publish that base under Apache-2.0. [Gemma model card](https://huggingface.co/google/gemma-4-E2B) · [Apache-2.0 terms](https://gemma.ai/resources/apache-2/)

The Git repository does not contain the base checkpoint or adapter binaries. The `v0.3.0` GitHub Release includes a separate archive with the rap, preference, and continuation adapters, plus an integrity manifest. It contains no lyric corpus, prompts, blind-test questions, audio or base checkpoint. The adapters were trained with lyric-derived material. Publishing the model artifacts does not publish or grant rights to that material. Users remain responsible for their own use of the adapters and for obtaining the base model under its upstream terms.

## DSH preset

See the bundle's [third-party notices](integrations/dsh-flow-score-preset/THIRD_PARTY_NOTICES.md) for the protected workspace and FL Studio skill derived from the MIT-declared reference preset.

## Redistributing Flow Score

When distributing GPL-covered source, keep applicable copyright, license and warranty notices and give recipients a copy of the GPL. Modified versions must prominently state that they were changed, give a relevant date and identify the GPL terms. Distribute a covered combined work as a whole under GPL terms, preserving the third-party notices above. [GPLv3 sections 4–5](https://www.gnu.org/licenses/gpl-3.0.en.html#section4)

When distributing a GPL-covered work in non-source form, provide its Corresponding Source by a method allowed by GPLv3 section 6. Corresponding Source includes applicable build and installation scripts and any required component source within the definition in section 1. For downloads under section 6(d), offer equivalent access to that source at no further charge and give clear directions if another server hosts it. [GPLv3 section 1](https://www.gnu.org/licenses/gpl-3.0.en.html#section1) · [GPLv3 section 6](https://www.gnu.org/licenses/gpl-3.0.en.html#section6)

Separately acquired dictionary data, model weights and other assets keep the license terms supplied by their sources. [Mumble Rhyme dependency, dictionary and model notices](https://github.com/LiweiDonVee/mumble-rhyme/blob/addeb95e87b46f66241524b62b648169cfcffe1e/THIRD_PARTY_NOTICES.md)
